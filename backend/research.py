# Web research for Part B Step 4: fetches source text from trusted tax websites only.
#
# Config settings used from backend/config.py (all already present):
#   TAVILY_API_KEY   -> secret key loaded from .env (never printed or hard-coded)
#   TRUSTED_DOMAINS  -> allowlist of official domains; checked again in code here
#   MAX_SOURCES      -> max results requested from Tavily (recommended 3 to 5)
#   MAX_SOURCE_CHARS -> max characters kept per source page
#   CACHE_PATH       -> data/search_cache.json for saving repeated queries
#
# Safety rules:
#   - Only exact hosts listed in TRUSTED_DOMAINS are accepted. A subdomain such as
#     www.incometax.gov.in must be added explicitly to TRUSTED_DOMAINS if wanted.
#   - Any missing key, network error, bad response, or non-trusted URL is skipped.
#   - On failure return [] instead of crashing or widening to untrusted websites.
#
# Install dependency if missing: venv/bin/pip install tavily-python

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from backend import config

# Tavily's official Python SDK. Imported defensively so a missing package fails safe.
try:
    from tavily import TavilyClient
except ImportError:  # pragma: no cover - only when the dependency is not installed
    TavilyClient = None  # type: ignore[assignment,misc]

# One lock protects cache reads/writes so two requests cannot corrupt search_cache.json.
_CACHE_LOCK = threading.Lock()


def _normalize_query(query: str) -> str:
    """Lowercase and collapse whitespace so the same query hits the same cache key."""
    return " ".join((query or "").lower().split())


def _trusted_domains() -> list[str]:
    """Return the configured trusted domains as a clean list of strings."""
    domains = getattr(config, "TRUSTED_DOMAINS", []) or []
    return [str(domain).strip().lower() for domain in domains if str(domain).strip()]


def _cache_key(query: str) -> str:
    """Build a cache key from the normalized query plus sorted trusted domains."""
    normalized_query = _normalize_query(query)
    # Sorting makes the key stable even if someone reorders TRUSTED_DOMAINS in config.
    sorted_domains = sorted(set(_trusted_domains()))
    return f"{normalized_query}||{','.join(sorted_domains)}"


def _normalize_domain(domain: str) -> str:
    """Turn a config domain entry into a bare lowercase hostname."""
    value = (domain or "").strip().lower()
    if not value:
        return ""
    # Allow entries that accidentally include a scheme or path like "https://example.gov.in/".
    if "://" in value:
        try:
            value = urlparse(value).hostname or ""
        except ValueError:
            return ""
    else:
        value = value.split("/", 1)[0]
    return value.strip().rstrip(".")


def _is_trusted_url(url: str, trusted_domains: list[str]) -> bool:
    """Second allowlist check in code: True only if URL's exact host is trusted."""
    if not isinstance(url, str) or not url.strip():
        return False

    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False

    # Only normal web links are allowed (no file://, javascript:, etc.).
    if parsed.scheme.lower() not in ("http", "https"):
        return False

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False

    allowed_hosts = {
        _normalize_domain(domain)
        for domain in trusted_domains
        if _normalize_domain(domain)
    }
    # Exact hostname match: subdomains match only when explicitly listed in config.
    return host in allowed_hosts


def _validate_cached_results(value: Any) -> list[dict[str, str]] | None:
    """Return a clean copy of cached items, or None if the cache entry is malformed."""
    if not isinstance(value, list):
        return None

    cleaned: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            return None
        if not all(
            isinstance(item.get(field), str) for field in ("url", "title", "text")
        ):
            return None
        cleaned.append(
            {
                "url": item["url"],
                "title": item["title"],
                "text": item["text"],
            }
        )
    return cleaned


def _read_cache_unlocked() -> dict[str, Any]:
    """Read the cache JSON file. Caller must hold _CACHE_LOCK."""
    cache_path = Path(config.CACHE_PATH)
    if not cache_path.exists():
        return {}

    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # A broken cache is disposable: treat it as empty and rebuild on the next save.
        return {}

    return data if isinstance(data, dict) else {}


def _write_cache_unlocked(cache: dict[str, Any]) -> None:
    """Safely write the cache JSON with a temp file + flush/fsync + atomic replace."""
    cache_path = Path(config.CACHE_PATH)
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    # Temp file in data/ keeps os.replace() atomic on the same filesystem.
    fd, tmp_name = tempfile.mkstemp(
        prefix=".search_cache_",
        suffix=".tmp",
        dir=str(cache_path.parent),
    )
    tmp_path = Path(tmp_name)

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(cache, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.write("\n")
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, cache_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _positive_int_setting(name: str, default: int) -> int:
    """Read a positive integer config setting safely, falling back on bad values."""
    raw_value = getattr(config, name, default)
    if isinstance(raw_value, bool):
        return default
    try:
        value = int(raw_value)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if value > 0 else default


def _call_tavily(query: str) -> list[dict[str, str]] | None:
    """Call Tavily and return cleaned trusted results, or None if the call failed.

    Returning None means "temporary failure; do not cache this empty answer".
    Returning [] means "the call worked, but no trusted usable results came back".
    """
    api_key = str(getattr(config, "TAVILY_API_KEY", "") or "").strip()
    if not api_key:
        # Missing key is a setup problem, not a real empty search. Do not cache.
        print(
            "Research skipped: TAVILY_API_KEY is missing. Add TAVILY_API_KEY=... "
            "to .env and try again."
        )
        return None

    if TavilyClient is None:
        print(
            "Research skipped: tavily-python is not installed. "
            "Run: venv/bin/pip install tavily-python"
        )
        return None

    trusted_domains = _trusted_domains()
    if not trusted_domains:
        # No trusted domains means no result can ever pass the allowlist.
        return None

    max_results = _positive_int_setting("MAX_SOURCES", 4)
    max_chars = _positive_int_setting("MAX_SOURCE_CHARS", 4000)

    try:
        client = TavilyClient(api_key=api_key)
        response = client.search(
            query=query,
            include_domains=trusted_domains,
            max_results=max_results,
        )
    except Exception as exc:
        # Network, quota, auth or unexpected SDK error: fail safe and do not crash.
        # Never print the raw exception text because it could echo the API key.
        print(f"Research skipped: Tavily search failed ({type(exc).__name__}).")
        return None

    raw_results = response.get("results", []) if isinstance(response, dict) else []
    if not isinstance(raw_results, list):
        return []

    valid_results: list[dict[str, str]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue

        url = item.get("url", "")
        # Second domain check in code, even though Tavily already filtered domains.
        if not _is_trusted_url(url, trusted_domains):
            continue

        text = item.get("content", "")
        if not isinstance(text, str) or not text.strip():
            # Skip pages without useful text (for example unreadable PDFs).
            continue

        title = item.get("title", "")
        if not isinstance(title, str):
            title = ""

        valid_results.append(
            {
                "url": url.strip(),
                "title": title.strip(),
                # Trim each page so prompts stay small and cheap.
                "text": text.strip()[:max_chars],
            }
        )
        if len(valid_results) >= max_results:
            break

    return valid_results


def research(query: str) -> list[dict[str, str]]:
    """Return trusted web results for a query as a list of {url, title, text}.

    Checks data/search_cache.json first. On a cache miss, calls Tavily and saves
    valid trusted results to the cache. Returns [] on any failure.
    """
    if not isinstance(query, str) or not _normalize_query(query):
        return []

    cache_key = _cache_key(query)

    # Cache-first lookup under the lock so a cache hit spends no Tavily quota.
    with _CACHE_LOCK:
        cache = _read_cache_unlocked()
        if cache_key in cache:
            cached = _validate_cached_results(cache[cache_key])
            if cached is not None:
                return cached

    # Cache miss: call the web. The network call happens outside the lock so
    # other readers are not blocked for the entire Tavily request.
    try:
        results = _call_tavily(query)
    except Exception as exc:
        # Fail safe on unexpected helper errors and never cache the failure.
        print(f"Research skipped: Tavily helper failed ({type(exc).__name__}).")
        return []
    if results is None:
        # Failure or missing key: return [] and leave the cache unchanged.
        return []

    # Re-read the cache under the lock before saving so concurrent entries are kept.
    with _CACHE_LOCK:
        cache = _read_cache_unlocked()
        cache[cache_key] = results
        try:
            _write_cache_unlocked(cache)
        except OSError:
            # Failing to save the cache must not break a successful search.
            pass

    return results


if __name__ == "__main__":
    # Smoke test: real query, cache hit, non-tax/empty query, missing-key behavior,
    # plus local allowlist checks that spend no API credits.
    failures = 0

    # 1. Real tax query should return at least two trusted results with trimmed text.
    real_query = "What is TDS on rent under Section 194I India income tax?"
    results = research(real_query)
    trusted_ok = all(
        _is_trusted_url(item["url"], _trusted_domains()) for item in results
    )
    text_ok = all(
        0 < len(item["text"]) <= int(config.MAX_SOURCE_CHARS) for item in results
    )
    real_ok = len(results) >= 2 and trusted_ok and text_ok
    failures += 0 if real_ok else 1
    print(
        f"[{'PASS' if real_ok else 'FAIL'}] Real tax query returned {len(results)} "
        f"result(s), all trusted={trusted_ok}, text trimmed={text_ok}"
    )
    for item in results:
        print(f"    - {item['title']} | {item['url']} | {len(item['text'])} chars")

    # 2. Repeat the same query: should come from cache without calling Tavily.
    original_client = TavilyClient

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Tavily was called on a cache hit!")

    try:
        globals()["TavilyClient"] = fail_if_called
        cached_results = research(real_query)
    finally:
        globals()["TavilyClient"] = original_client
    cache_hit_ok = cached_results == results
    failures += 0 if cache_hit_ok else 1
    print(
        f"[{'PASS' if cache_hit_ok else 'FAIL'}] Repeat query served from cache "
        "without calling Tavily"
    )

    # 3. Empty query returns []; a response with only untrusted/empty items also returns [].
    empty_results = research("")

    class _UntrustedClient:
        """Fake Tavily client returning one untrusted URL and one empty-text item."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def search(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "results": [
                    {
                        "url": "https://untrusted-example.com/tax",
                        "title": "Untrusted",
                        "content": "Should be dropped by the allowlist.",
                    },
                    {
                        "url": "https://incometaxindia.gov.in/empty-page",
                        "title": "Empty",
                        "content": "   ",
                    },
                ]
            }

    no_trusted_query = "__no_trusted_results_smoke_test_query__"
    original_client = TavilyClient
    try:
        globals()["TavilyClient"] = _UntrustedClient
        no_trusted_results = research(no_trusted_query)
    finally:
        globals()["TavilyClient"] = original_client
    non_tax_ok = (
        empty_results == []
        and no_trusted_results == []
        # Empty/untrusted successful responses are cached so repeats spend no quota.
        and _cache_key(no_trusted_query) in _read_cache_unlocked()
    )
    failures += 0 if non_tax_ok else 1
    print(
        f"[{'PASS' if non_tax_ok else 'FAIL'}] Empty query and untrusted/empty results "
        f"return [] (empty={empty_results}, untrusted={no_trusted_results})"
    )

    # 4. Missing key: use a fresh query, temporarily set the key empty, expect [] no crash.
    original_api_key = config.TAVILY_API_KEY
    try:
        config.TAVILY_API_KEY = ""
        missing_key_results = research("__missing_key_smoke_test_query__")
    finally:
        config.TAVILY_API_KEY = original_api_key
    missing_key_ok = missing_key_results == []
    failures += 0 if missing_key_ok else 1
    print(
        f"[{'PASS' if missing_key_ok else 'FAIL'}] Missing TAVILY_API_KEY returns [] "
        "without crashing"
    )

    # 5. Local allowlist checks (no API calls): exact host only, no lookalikes.
    allowed = ["incometax.gov.in"]
    allowlist_cases: list[tuple[str, list[str], bool]] = [
        ("https://incometax.gov.in/page", allowed, True),
        ("https://www.incometax.gov.in/page", allowed, False),
        ("https://www.incometax.gov.in/page", ["www.incometax.gov.in"], True),
        ("https://incometax.gov.in.evil.com/page", allowed, False),
        ("https://notincometax.gov.in/page", allowed, False),
        ("ftp://incometax.gov.in/page", allowed, False),
    ]
    for url, domain_list, expected in allowlist_cases:
        actual = _is_trusted_url(url, domain_list)
        ok = actual == expected
        failures += 0 if ok else 1
        print(f"[{'PASS' if ok else 'FAIL'}] Allowlist {url} -> expected={expected}, actual={actual}")

    if failures:
        raise SystemExit(f"{failures} test(s) failed")
    print("All research tests passed.")
