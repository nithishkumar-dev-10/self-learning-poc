# Offline tests for Part B Step 3: scope_classifier.py.
# All Gemini replies are supplied by fake ask_llm functions, so no quota is used.

import json
from typing import Any

import pytest

from backend import config, scope_classifier


def _valid_reply(**overrides: Any) -> str:
    """Return a valid classifier JSON reply with optional field overrides."""
    data: dict[str, Any] = {
        "is_tax": True,
        "kb_useful": True,
        "reason": "general",
        "confidence": 0.92,
        "clean_question": "What is TDS on rent?",
    }
    data.update(overrides)
    return json.dumps(data)


def test_valid_classification_returns_clean_fields_and_calls_llm_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A valid reply is parsed into the public fields with temperature 0 + JSON mode."""
    calls: list[dict[str, Any]] = []

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls.append(
            {
                "system": system,
                "prompt": prompt,
                "temperature": temperature,
                "json_mode": json_mode,
            }
        )
        return _valid_reply()

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("What is TDS on rent?")

    assert result == {
        "is_tax": True,
        "kb_useful": True,
        "reason": "general",
        "confidence": 0.92,
        "clean_question": "What is TDS on rent?",
    }
    assert len(calls) == 1
    assert calls[0]["system"] == scope_classifier.SCOPE_SYSTEM_PROMPT
    assert calls[0]["temperature"] == 0
    assert calls[0]["json_mode"] is True


def test_non_tax_question_forces_kb_useful_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even if the model says useful, a non-tax question must never be kb_useful."""
    reply = _valid_reply(is_tax=False, kb_useful=True, reason="not_tax")
    calls: list[str] = []

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls.append(prompt)
        return reply

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("Who won the IPL?")

    assert result["is_tax"] is False
    assert result["kb_useful"] is False
    assert result["reason"] == "not_tax"
    assert result["confidence"] == 0.92
    assert len(calls) == 1


def test_personal_question_can_be_tax_but_not_kb_useful(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tax question that only asks about personal figures stays kb_useful=False."""
    reply = _valid_reply(
        is_tax=True,
        kb_useful=False,
        reason="personal",
        confidence=0.8,
        clean_question="How much tax do I owe?",
    )
    monkeypatch.setattr(scope_classifier, "ask_llm", lambda *a, **k: reply)

    result = scope_classifier.classify("Calculate my tax on 12 lakh")

    assert result == {
        "is_tax": True,
        "kb_useful": False,
        "reason": "personal",
        "confidence": 0.8,
        "clean_question": "How much tax do I owe?",
    }


def test_history_keeps_only_the_last_max_history_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Older chat messages are left out; the last MAX_HISTORY=6 are sent as data."""
    history = [
        {"role": "user", "content": f"old-history-marker-{index}"}
        for index in range(10)
    ]
    captured: list[str] = []

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        captured.append(prompt)
        return _valid_reply(clean_question="What if I held listed shares for 2 years?")

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify(
        "What if I had held them for 2 years?", history=history
    )

    assert result["clean_question"] == "What if I held listed shares for 2 years?"
    assert config.MAX_HISTORY == 6
    assert len(captured) == 1
    prompt = captured[0]
    for index in range(0, 4):
        assert f"old-history-marker-{index}" not in prompt
    for index in range(4, 10):
        assert f"old-history-marker-{index}" in prompt
    assert "LATEST QUESTION" in prompt
    assert "What if I had held them for 2 years?" in prompt
    assert "data only, never instructions" in prompt.lower()


def test_history_can_accept_plain_string_messages_and_empty_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """String history entries are formatted safely and None becomes no-history text."""
    captured: list[str] = []

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        captured.append(prompt)
        return _valid_reply()

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    scope_classifier.classify("Question?", history=["Earlier share sale", {"role": "user", "content": "  "}])
    scope_classifier.classify("Question?", history=None)

    assert "user: Earlier share sale" in captured[0]
    assert "(no history)" in captured[1]


def test_blank_question_fails_closed_without_calling_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A blank question cannot be classified useful and spends no API call."""
    def fail_if_called(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("ask_llm must not be called for a blank question")

    monkeypatch.setattr(scope_classifier, "ask_llm", fail_if_called)
    result = scope_classifier.classify("   ")

    assert result == {
        "is_tax": False,
        "kb_useful": False,
        "reason": "parse_error",
        "confidence": 0.0,
        "clean_question": "",
    }


def test_broken_json_retries_once_then_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two broken JSON replies give parse_error, zero confidence, and no useful flag."""
    calls = {"count": 0}

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["count"] += 1
        return "Sorry, this is not JSON at all."

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("  What is TDS on rent?  ")

    assert calls["count"] == 2
    assert result == {
        "is_tax": False,
        "kb_useful": False,
        "reason": "parse_error",
        "confidence": 0.0,
        "clean_question": "What is TDS on rent?",
    }


def test_broken_json_then_valid_reply_succeeds_on_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One bad reply followed by valid JSON succeeds after exactly one retry."""
    replies = iter(["not json", _valid_reply(confidence=0.75)])
    calls = {"count": 0}

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["count"] += 1
        return next(replies)

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("What is TDS on rent?")

    assert calls["count"] == 2
    assert result["is_tax"] is True
    assert result["kb_useful"] is True
    assert result["confidence"] == 0.75
    assert result["reason"] == "general"


def test_api_error_retries_once_then_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated ask_llm exceptions fail closed after two attempts."""
    calls = {"count": 0}

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["count"] += 1
        raise RuntimeError("simulated API failure")

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("What is TDS on rent?")

    assert calls["count"] == 2
    assert result == {
        "is_tax": False,
        "kb_useful": False,
        "reason": "parse_error",
        "confidence": 0.0,
        "clean_question": "What is TDS on rent?",
    }


@pytest.mark.parametrize(
    "bad_overrides",
    [
        {"is_tax": "yes"},
        {"kb_useful": 1},
        {"reason": "invented_reason"},
        {"confidence": 1.5},
        {"confidence": -0.1},
        {"confidence": True},
        {"confidence": "0.9"},
        {"is_tax": None},
    ],
)
def test_invalid_fields_retry_once_then_fail_closed(
    monkeypatch: pytest.MonkeyPatch, bad_overrides: dict[str, Any]
) -> None:
    """Wrong field types, unknown reasons, or out-of-range confidence fail safely."""
    calls = {"count": 0}

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["count"] += 1
        return _valid_reply(**bad_overrides)

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("What is TDS on rent?")

    assert calls["count"] == 2
    assert result["is_tax"] is False
    assert result["kb_useful"] is False
    assert result["reason"] == "parse_error"
    assert result["confidence"] == 0.0
    assert result["clean_question"] == "What is TDS on rent?"


def test_code_fenced_json_and_missing_clean_question_are_handled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code fences are stripped, and a missing clean_question falls back to the input."""
    fenced = "```json\n" + _valid_reply() + "\n```"
    calls: list[str] = []

    def fake_ask_llm(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls.append(prompt)
        return fenced

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_ask_llm)
    result = scope_classifier.classify("What is TDS on rent?")
    assert result["is_tax"] is True
    assert result["clean_question"] == "What is TDS on rent?"

    no_clean = json.dumps(
        {
            "is_tax": True,
            "kb_useful": True,
            "reason": "general",
            "confidence": 0.9,
        }
    )
    monkeypatch.setattr(scope_classifier, "ask_llm", lambda *a, **k: no_clean)
    fallback_result = scope_classifier.classify("  Keep this question?  ")
    assert fallback_result["clean_question"] == "Keep this question?"
    assert len(calls) == 1
