# Checks whether the tax bot's reply is its "I don't know" fallback message (Part B Step 2).
# This is rule-based on purpose: fast, free, and predictable, with no AI call needed.
#
# Config note: backend/config.py must define FALLBACK_MESSAGE (the exact fallback sentence)
# and MATCH_MODE ("equals" or "contains"). If MATCH_MODE is missing, we safely default to
# "equals" so only an exact fallback reply counts as a gap.

from backend import config

# Quote characters removed from the start and end of text before comparing.
QUOTE_CHARS: str = "\"'`“”‘’"

# Punctuation removed from the end of text before comparing.
TRAILING_PUNCTUATION: str = ".,;:!?…"


def normalize_text(text: str) -> str:
    """Lowercase, trim, collapse spaces, and strip surrounding quotes/end punctuation."""
    # Defensive check: callers should pass a string, but a missing value becomes empty.
    if not isinstance(text, str):
        return ""

    # Lowercase so "SORRY" and "sorry" compare the same.
    cleaned = text.lower()

    # Collapse tabs/newlines/repeated spaces into single spaces and trim the ends.
    cleaned = " ".join(cleaned.split())

    # Repeatedly strip quotes and trailing punctuation because they can wrap each
    # other, for example: "Some reply." or "Some reply"! or "Some reply". 
    # We loop until nothing changes so every layer is removed.
    while True:
        before = cleaned
        cleaned = cleaned.strip().strip(QUOTE_CHARS).strip()
        cleaned = cleaned.rstrip(TRAILING_PUNCTUATION).strip()
        if cleaned == before:
            break

    return cleaned


def _match_mode() -> str:
    """Return the configured comparison mode, defaulting safely to 'equals'."""
    # Read at call time so changing config.MATCH_MODE takes effect immediately.
    mode = str(getattr(config, "MATCH_MODE", "equals") or "equals").strip().lower()
    # Any unknown mode falls back to strict "equals" (fail safe: avoid false gaps).
    return "contains" if mode == "contains" else "equals"


def is_gap(reply: str | None) -> bool:
    """Return True if the bot reply is the fallback message (meaning the bot did not know).

    Empty or whitespace-only (or None) replies are treated as NOT a gap. Reasoning:
    the gap detector's job is to spot the bot's known fallback sentence. A blank reply
    usually means something else went wrong (network error, empty stream) and should be
    handled as an error, not trigger a research run. This choice is documented here so
    callers can check for blank replies separately if needed.
    """
    normalized_reply = normalize_text(reply or "")
    if not normalized_reply:
        return False

    normalized_fallback = normalize_text(config.FALLBACK_MESSAGE)
    mode = _match_mode()

    if mode == "contains":
        # "contains" mode covers bots that wrap the fallback sentence in extra text.
        return normalized_fallback in normalized_reply

    # Default "equals" mode: whole normalized reply must match the fallback message.
    return normalized_reply == normalized_fallback


if __name__ == "__main__":
    # Simple test runner: prints actual vs expected for each case and exits 1 on failure.
    fallback = config.FALLBACK_MESSAGE

    cases: list[tuple[str, str | None, bool]] = [
        ("Exact fallback", fallback, True),
        ("UPPERCASE fallback", fallback.upper(), True),
        ("Extra spaces", f"  {fallback.replace(' ', '   ')}  ", True),
        ("Quoted/punctuated fallback", f'  "{fallback}"!  ', True),
        (
            "Normal KB answer",
            "TDS on rent is 10% under Section 194-I when monthly rent exceeds Rs 50,000.",
            False,
        ),
        (
            "Partial near-miss",
            "Sorry, I don't have enough information to answer that.",
            False,
        ),
        ("Empty string", "", False),
        ("None reply", None, False),
    ]

    failures = 0
    print("MATCH_MODE = equals (default)")
    for label, reply, expected in cases:
        actual = is_gap(reply)
        ok = actual == expected
        failures += 0 if ok else 1
        print(f"[{'PASS' if ok else 'FAIL'}] {label}: expected={expected}, actual={actual}")

    # Test "contains" mode where a real bot wraps the fallback in extra text.
    original_mode = getattr(config, "MATCH_MODE", "equals")
    try:
        config.MATCH_MODE = "contains"
        wrapped = f"Sorry about that! {fallback} Please ask about taxes only."
        contains_cases: list[tuple[str, str | None, bool]] = [
            ("Contains mode: wrapper text around fallback", wrapped, True),
            (
                "Contains mode: normal KB answer",
                "TDS on rent is 10% under Section 194-I when monthly rent exceeds Rs 50,000.",
                False,
            ),
        ]
        print("MATCH_MODE = contains")
        for label, reply, expected in contains_cases:
            actual = is_gap(reply)
            ok = actual == expected
            failures += 0 if ok else 1
            print(
                f"[{'PASS' if ok else 'FAIL'}] {label}: expected={expected}, actual={actual}"
            )
    finally:
        # Always restore the original setting, even if a test raised an error.
        config.MATCH_MODE = original_mode

    if failures:
        raise SystemExit(f"{failures} test(s) failed")
    print("All gap detector tests passed.")
