# Offline tests for Part B Step 2: gap_detector.py.

import pytest

from backend import config, gap_detector


@pytest.mark.parametrize(
    "reply",
    [
        config.FALLBACK_MESSAGE,
        config.FALLBACK_MESSAGE.upper(),
        f"  {config.FALLBACK_MESSAGE.replace(' ', '   ')}  ",
        f'"{config.FALLBACK_MESSAGE}"',
        f"'{config.FALLBACK_MESSAGE}!'",
        f"  {config.FALLBACK_MESSAGE}...  ",
    ],
)
def test_exact_fallback_with_formatting_is_a_gap(reply: str) -> None:
    """Case, whitespace, quotes and end punctuation do not hide the exact fallback."""
    assert gap_detector.is_gap(reply) is True


@pytest.mark.parametrize(
    "reply",
    [
        "TDS on rent is 10% under Section 194-I.",
        "Sorry, I don't have enough information to answer that.",
        f"Sorry about that! {config.FALLBACK_MESSAGE}",
        "The fallback is not this sentence.",
    ],
)
def test_normal_and_partial_replies_are_not_gaps(reply: str) -> None:
    """In strict equals mode only the whole fallback sentence counts as a gap."""
    assert gap_detector.is_gap(reply) is False


@pytest.mark.parametrize("reply", ["", "   \n\t  ", None])
def test_blank_or_none_reply_is_not_a_gap(reply: str | None) -> None:
    """A blank reply is treated as an error, not as the bot's known fallback."""
    assert gap_detector.is_gap(reply) is False


def test_contains_mode_matches_wrapped_fallback_and_ignores_normal_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MATCH_MODE='contains' accepts fallback text wrapped in extra words."""
    monkeypatch.setattr(config, "MATCH_MODE", "contains")
    wrapped = f"Sorry about that! {config.FALLBACK_MESSAGE} Please ask taxes only."
    assert gap_detector.is_gap(wrapped) is True
    assert gap_detector.is_gap("TDS on rent is 10%.") is False


def test_unknown_match_mode_defaults_to_strict_equals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invalid MATCH_MODE never widens matching beyond exact equals."""
    monkeypatch.setattr(config, "MATCH_MODE", "prefix")
    assert gap_detector.is_gap(config.FALLBACK_MESSAGE) is True
    assert gap_detector.is_gap(f"Extra text {config.FALLBACK_MESSAGE}") is False


def test_custom_fallback_message_and_normalize_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """The configured fallback is read at call time and normalize_text is defensive."""
    monkeypatch.setattr(config, "FALLBACK_MESSAGE", "I do not know that tax rule.")
    assert gap_detector.is_gap("  i do not know that tax rule!  ") is True
    assert gap_detector.is_gap(config.FALLBACK_MESSAGE + " Extra") is False
    assert gap_detector.normalize_text(None) == ""  # type: ignore[arg-type]
    assert gap_detector.normalize_text(123) == ""  # type: ignore[arg-type]
