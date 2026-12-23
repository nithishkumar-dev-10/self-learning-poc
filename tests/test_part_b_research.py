# Offline tests for Part B Step 4: research.py.
# Tavily is replaced by fake clients and the cache lives in the fixture temp folder.

import json
from pathlib import Path
from typing import Any

import pytest

from backend import config, research


class _FakeTavily:
    """Configurable fake Tavily client that records constructor and search calls."""

    instances: list["_FakeTavily"] = []
    search_calls: list[dict[str, Any]] = []
    response: Any = {"results": []}
    error: Exception | None = None

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.instances.append(self)

    def search(self, **kwargs: Any) -> Any:
        self.search_calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


@pytest.fixture
def fake_tavily(monkeypatch: pytest.MonkeyPatch) -> type[_FakeTavily]:
    """Install a fresh fake Tavily class and test API key with call recorders."""
    class FakeTavily(_FakeTavily):
        instances = []
        search_calls = []
        response = {"results": []}
        error = None

    monkeypatch.setattr(research, "TavilyClient", FakeTavily)
    monkeypatch.setattr(config, "TAVILY_API_KEY", "test-tavily-key")
    return FakeTavily


def test_cache_miss_calls_tavily_filters_domains_trims_text_and_caches(
    monkeypatch: pytest.MonkeyPatch, fake_tavily: type[_FakeTavily]
) -> None:
    """Only exact trusted http(s) URLs with text are kept, trimmed and cached."""
    monkeypatch.setattr(config, "MAX_SOURCES", 2)
    monkeypatch.setattr(config, "MAX_SOURCE_CHARS", 50)
    trusted_url = "https://www.incometaxindia.gov.in/w/tds-rent"
    second_url = "https://incometax.gov.in/page-two"
    fake_tavily.response = {
        "results": [
            {
                "url": f"  {trusted_url}  ",
                "title": "  TDS on rent  ",
                "content": "Rent TDS details " + ("x" * 100),
            },
            {
                "url": "https://random-tax-blog.example.com/tds",
                "title": "Blog",
                "content": "Must be dropped as untrusted.",
            },
            {
                "url": "https://sub.incometax.gov.in/not-listed",
                "title": "Unlisted subdomain",
                "content": "Dropped because its exact host is not listed.",
            },
            {
                "url": "https://www.incometaxindia.gov.in/empty",
                "title": "Empty page",
                "content": "   ",
            },
            "not a dict",
            {
                "url": second_url,
                "title": 123,
                "content": "Second trusted result.",
            },
            {
                "url": "https://www.incometaxindia.gov.in/third",
                "title": "Over max sources",
                "content": "Should not be kept after MAX_SOURCES=2.",
            },
        ]
    }

    results = research.research("  What is TDS on rent?  ")

    assert len(results) == 2
    assert results[0]["url"] == trusted_url
    assert results[0]["title"] == "TDS on rent"
    assert len(results[0]["text"]) == 50
    assert results[1] == {"url": second_url, "title": "", "text": "Second trusted result."}

    assert len(fake_tavily.instances) == 1
    assert fake_tavily.instances[0].api_key == "test-tavily-key"
    assert fake_tavily.search_calls == [
        {
            "query": "  What is TDS on rent?  ",
            "include_domains": config.TRUSTED_DOMAINS,
            "max_results": 2,
        }
    ]

    cache_path = Path(config.CACHE_PATH)
    assert cache_path.exists()
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cache[research._cache_key("  What is TDS on rent?  ")] == results


def test_cache_hit_returns_saved_results_without_calling_tavily(
    monkeypatch: pytest.MonkeyPatch, fake_tavily: type[_FakeTavily]
) -> None:
    """Repeating the query in different case/spacing is served from the cache."""
    fake_tavily.response = {
        "results": [
            {
                "url": "https://incometax.gov.in/page",
                "title": "Official page",
                "content": "TDS on rent is 2%.",
            }
        ]
    }
    first_results = research.research("What is TDS on rent?")
    assert len(first_results) == 1

    class FailIfCalled:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("Tavily must not be created on a cache hit")

    monkeypatch.setattr(research, "TavilyClient", FailIfCalled)
    cached_results = research.research("  WHAT   is tds ON RENT?  ")

    assert cached_results == first_results
    assert cached_results is not first_results  # returned as a fresh cleaned copy


def test_second_layer_domain_allowlist_rejects_lookalikes_and_non_http(
    monkeypatch: pytest.MonkeyPatch, fake_tavily: type[_FakeTavily]
) -> None:
    """Even if Tavily returns bad URLs, exact hostname allowlisting drops them."""
    monkeypatch.setattr(config, "TRUSTED_DOMAINS", ["incometax.gov.in"])
    fake_tavily.response = {
        "results": [
            {
                "url": "https://www.incometax.gov.in/page",
                "title": "Subdomain not listed",
                "content": "Dropped.",
            },
            {
                "url": "https://incometax.gov.in.evil.com/page",
                "title": "Lookalike suffix",
                "content": "Dropped.",
            },
            {
                "url": "https://notincometax.gov.in/page",
                "title": "Lookalike prefix",
                "content": "Dropped.",
            },
            {
                "url": "ftp://incometax.gov.in/page",
                "title": "Wrong scheme",
                "content": "Dropped.",
            },
            {
                "url": "https://incometax.gov.in/good-page",
                "title": "Official page",
                "content": "Kept because the exact host is trusted.",
            },
        ]
    }

    results = research.research("What is TDS on rent?")

    assert [item["url"] for item in results] == ["https://incometax.gov.in/good-page"]
    assert len(fake_tavily.search_calls) == 1
    assert fake_tavily.search_calls[0]["include_domains"] == ["incometax.gov.in"]

    # Direct helper checks make the exact-host rule explicit.
    assert research._is_trusted_url("https://incometax.gov.in/a", ["incometax.gov.in"]) is True
    assert research._is_trusted_url("https://www.incometax.gov.in/a", ["incometax.gov.in"]) is False
    assert research._is_trusted_url(
        "https://www.incometax.gov.in/a", ["www.incometax.gov.in"]
    ) is True
    assert research._is_trusted_url("javascript:alert(1)", ["incometax.gov.in"]) is False


def test_trusted_domain_with_explicit_www_is_accepted(
    monkeypatch: pytest.MonkeyPatch, fake_tavily: type[_FakeTavily]
) -> None:
    """Subdomains listed explicitly in config are accepted while others stay out."""
    monkeypatch.setattr(
        config, "TRUSTED_DOMAINS", ["www.incometax.gov.in", "incometax.gov.in"]
    )
    fake_tavily.response = {
        "results": [
            {
                "url": "https://www.incometax.gov.in/page",
                "title": "Listed www host",
                "content": "Accepted.",
            },
            {
                "url": "https://other.incometax.gov.in/page",
                "title": "Not listed",
                "content": "Dropped.",
            },
        ]
    }

    results = research.research("What is the new tax regime?")
    assert [item["url"] for item in results] == ["https://www.incometax.gov.in/page"]


def test_missing_tavily_key_returns_empty_without_calling_client_or_caching(
    monkeypatch: pytest.MonkeyPatch, fake_tavily: type[_FakeTavily], capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing TAVILY_API_KEY is a setup error: return [] and do not cache it."""
    monkeypatch.setattr(config, "TAVILY_API_KEY", "")

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("TavilyClient must not be created without a key")

    monkeypatch.setattr(research, "TavilyClient", fail_if_called)
    results = research.research("What is TDS on rent?")

    assert results == []
    assert not Path(config.CACHE_PATH).exists()
    output = capsys.readouterr().out
    assert "TAVILY_API_KEY" in output
    assert "missing" in output.lower()


def test_empty_or_blank_query_returns_empty_without_calling_tavily(
    monkeypatch: pytest.MonkeyPatch, fake_tavily: type[_FakeTavily]
) -> None:
    """Blank queries cost no network call and never write the cache."""
    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Tavily must not be called for a blank query")

    monkeypatch.setattr(research, "TavilyClient", fail_if_called)

    assert research.research("") == []
    assert research.research("   \n\t ") == []
    assert not Path(config.CACHE_PATH).exists()


def test_tavily_exception_returns_empty_and_leaves_cache_unchanged(
    fake_tavily: type[_FakeTavily],
) -> None:
    """Network/API exceptions fail safe with [] and are not cached."""
    fake_tavily.error = RuntimeError("simulated network failure")

    assert research.research("What is TDS on rent?") == []
    assert len(fake_tavily.search_calls) == 1
    assert not Path(config.CACHE_PATH).exists()


def test_successful_empty_or_all_untrusted_response_is_cached(
    fake_tavily: type[_FakeTavily],
) -> None:
    """A working search with zero trusted results returns [] and is cached as empty."""
    fake_tavily.response = {
        "results": [
            {
                "url": "https://untrusted-example.com/tax",
                "title": "Untrusted",
                "content": "No trusted sources.",
            },
            {
                "url": "https://incometaxindia.gov.in/empty-page",
                "title": "Empty",
                "content": "   ",
            },
        ]
    }

    assert research.research("Rare no-trusted-results query") == []
    cache_path = Path(config.CACHE_PATH)
    assert cache_path.exists()
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    key = research._cache_key("Rare no-trusted-results query")
    assert cache[key] == []

    class FailIfCalled:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("Cached empty result must be used without calling Tavily")

    # Use monkeypatch-free class swap because this test does not take monkeypatch.
    original_client = research.TavilyClient
    try:
        research.TavilyClient = FailIfCalled  # type: ignore[assignment]
        assert research.research("Rare no-trusted-results query") == []
    finally:
        research.TavilyClient = original_client


def test_malformed_cache_entry_is_ignored_and_refetched(
    fake_tavily: type[_FakeTavily],
) -> None:
    """A corrupt cached value is ignored and replaced by a fresh trusted search."""
    query = "Malformed cache query"
    cache_path = Path(config.CACHE_PATH)
    cache = {research._cache_key(query): [{"url": "https://incometax.gov.in", "title": "x"}]}
    cache_path.write_text(json.dumps(cache), encoding="utf-8")

    fake_tavily.response = {
        "results": [
            {
                "url": "https://incometax.gov.in/fresh",
                "title": "Fresh",
                "content": "Fresh trusted content.",
            }
        ]
    }
    results = research.research(query)

    assert results == [
        {
            "url": "https://incometax.gov.in/fresh",
            "title": "Fresh",
            "text": "Fresh trusted content.",
        }
    ]
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved[research._cache_key(query)] == results


@pytest.mark.parametrize("invalid_limit", ["bad", None, True, -3, 0])
def test_invalid_research_limits_fall_back_safely(
    monkeypatch: pytest.MonkeyPatch,
    fake_tavily: type[_FakeTavily],
    invalid_limit: Any,
) -> None:
    """Malformed MAX_SOURCES/MAX_SOURCE_CHARS never raise; safe defaults apply."""
    monkeypatch.setattr(config, "MAX_SOURCES", invalid_limit)
    monkeypatch.setattr(config, "MAX_SOURCE_CHARS", invalid_limit)
    fake_tavily.response = {
        "results": [
            {
                "url": "https://incometax.gov.in/page",
                "title": "Official page",
                "content": "Valid trusted content for the malformed limit check.",
            }
        ]
    }

    results = research.research(f"Limit fallback query {invalid_limit!r}")

    assert results == [
        {
            "url": "https://incometax.gov.in/page",
            "title": "Official page",
            "text": "Valid trusted content for the malformed limit check.",
        }
    ]
    assert fake_tavily.search_calls[0]["max_results"] == 4


def test_research_catches_unexpected_helper_exception_and_does_not_cache(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unexpected _call_tavily exception returns [] and leaves cache untouched."""
    raw_detail = "secret-helper-detail /private/tmp/leaked"

    def boom(query: str) -> Any:
        raise RuntimeError(raw_detail)

    monkeypatch.setattr(research, "_call_tavily", boom)
    query = "Unexpected helper failure query"

    assert research.research(query) == []

    out = capsys.readouterr().out
    assert "Research skipped: Tavily helper failed (RuntimeError)." in out
    assert raw_detail not in out
    assert "secret-helper-detail" not in out
    cache_path = Path(config.CACHE_PATH)
    assert not cache_path.exists() or research._cache_key(query) not in json.loads(
        cache_path.read_text(encoding="utf-8")
    )


@pytest.mark.live
def test_live_research_smoke() -> None:
    """Opt-in live smoke check: one real trusted Tavily search (uses API quota).

    Run explicitly with:
        venv/bin/python -m pytest -m live tests/test_part_b_research.py
    """
    if research.TavilyClient is None:
        pytest.skip("tavily-python is not installed; run pip install tavily-python")
    if not str(getattr(config, "TAVILY_API_KEY", "") or "").strip():
        pytest.skip("TAVILY_API_KEY is missing from .env; skip live research smoke test")

    results = research.research("What is TDS on rent under Section 194-I India income tax?")

    assert results, "live trusted search returned no usable sources"
    assert all(
        research._is_trusted_url(item["url"], config.TRUSTED_DOMAINS)
        for item in results
    )
    assert all(0 < len(item["text"]) <= config.MAX_SOURCE_CHARS for item in results)
