# Offline unit tests for Part A: backend/llm.py and backend/tax_bot.py.
# The Gemini SDK and ask_llm are faked; all storage paths come from conftest.py.

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend import config, kb_store, llm, tax_bot

FALLBACK = config.FALLBACK_MESSAGE


class _FakeModels:
    """Fake Gemini models resource that records calls and returns a scripted reply."""

    def __init__(self, reply_text: Any = "ok", error: Exception | None = None) -> None:
        self.reply_text = reply_text
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.reply_text)


class _FakeClient:
    """Fake google-genai Client that stores the API key and exposes fake models."""

    def __init__(self, api_key: str, fake_models: _FakeModels) -> None:
        self.api_key = api_key
        self.models = fake_models


def _install_fake_gemini(
    monkeypatch: pytest.MonkeyPatch,
    reply_text: Any = "ok",
    error: Exception | None = None,
) -> tuple[list[str], _FakeModels]:
    """Patch llm.genai.Client and return (seen_api_keys, fake_models)."""
    seen_keys: list[str] = []
    models = _FakeModels(reply_text=reply_text, error=error)

    def fake_client(api_key: str) -> _FakeClient:
        seen_keys.append(api_key)
        return _FakeClient(api_key, models)

    monkeypatch.setattr(llm.genai, "Client", fake_client)
    monkeypatch.setattr(llm, "GEMINI_API_KEY", "unit-test-gemini-key")
    monkeypatch.setattr(llm, "MODEL_NAME", "unit-test-model")
    return seen_keys, models


def test_ask_llm_uses_default_temperature_and_configured_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain call uses TEMPERATURE, model, system text, prompt and no JSON mode."""
    keys, models = _install_fake_gemini(monkeypatch, reply_text="  hello  ")

    result = llm.ask_llm("System text", "User prompt")

    assert result == "hello"
    assert keys == ["unit-test-gemini-key"]
    assert len(models.calls) == 1
    call = models.calls[0]
    assert call["model"] == "unit-test-model"
    assert call["contents"] == "User prompt"
    generation_config = call["config"]
    assert generation_config.temperature == llm.TEMPERATURE
    assert generation_config.system_instruction == "System text"
    assert generation_config.response_mime_type is None


def test_ask_llm_override_temperature_and_json_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit temperature=0 and json_mode add JSON instruction and MIME type."""
    _, models = _install_fake_gemini(monkeypatch, reply_text='{"ok": true}')

    result = llm.ask_llm("Base system", "Return JSON", temperature=0, json_mode=True)

    assert result == '{"ok": true}'
    generation_config = models.calls[0]["config"]
    assert generation_config.temperature == 0
    assert generation_config.response_mime_type == "application/json"
    assert generation_config.system_instruction.startswith("Base system\n\n")
    assert llm.JSON_MODE_INSTRUCTION in generation_config.system_instruction


def test_ask_llm_json_mode_with_empty_system_still_adds_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """json_mode with no system prompt sends only the JSON-only instruction."""
    _, models = _install_fake_gemini(monkeypatch, reply_text="{}")

    llm.ask_llm("", "Return JSON", temperature=0, json_mode=True)

    generation_config = models.calls[0]["config"]
    assert generation_config.system_instruction == llm.JSON_MODE_INSTRUCTION
    assert generation_config.response_mime_type == "application/json"


@pytest.mark.parametrize("empty_reply", ["", "   \n\t ", None])
def test_ask_llm_empty_reply_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch, empty_reply: Any
) -> None:
    """Blank or missing Gemini text fails with a helpful RuntimeError."""
    _install_fake_gemini(monkeypatch, reply_text=empty_reply)

    with pytest.raises(RuntimeError, match="empty response") as exc_info:
        llm.ask_llm("system", "prompt")

    assert "unit-test-model" in str(exc_info.value)


def test_ask_llm_exception_redacts_api_key_and_keeps_setup_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream exceptions never expose the Gemini key in the raised message."""
    secret = "unit-test-gemini-key"
    _install_fake_gemini(
        monkeypatch,
        error=RuntimeError(f"upstream rejected key {secret}"),
    )

    with pytest.raises(RuntimeError) as exc_info:
        llm.ask_llm("system", "prompt")

    message = str(exc_info.value)
    assert secret not in message
    assert "[REDACTED]" in message
    assert "GEMINI_API_KEY" in message
    assert "MODEL_NAME" in message
    assert isinstance(exc_info.value.__cause__, RuntimeError)


def test_format_kb_context_includes_id_topic_and_content() -> None:
    """Every KB entry becomes a numbered block with its id, topic and facts."""
    entries = [
        {"id": "kb_001", "topic": "PAN basics", "content": "PAN has ten characters."},
        {"id": "kb_002", "topic": "Form 16", "content": "Issued by the employer."},
    ]

    context = tax_bot._format_kb_context(entries)

    assert context == (
        "[1] (kb_001) PAN basics\nPAN has ten characters.\n\n"
        "[2] (kb_002) Form 16\nIssued by the employer."
    )


def test_answer_blank_question_returns_fallback_without_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blank questions spend no API call and return the exact fallback."""
    monkeypatch.setattr(
        tax_bot, "ask_llm", lambda *a, **k: pytest.fail("ask_llm must not run")
    )

    assert tax_bot.answer("   \n\t ") == FALLBACK


def test_answer_empty_kb_returns_fallback_without_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty isolated KB short-circuits before calling Gemini."""
    monkeypatch.setattr(
        tax_bot, "ask_llm", lambda *a, **k: pytest.fail("ask_llm must not run")
    )

    assert kb_store.load_kb() == []
    assert tax_bot.answer("What is PAN?") == FALLBACK


def test_answer_corrupt_kb_propagates_clear_load_error() -> None:
    """A corrupt KB fails visibly as KBLoadError instead of pretending to know."""
    Path(config.KB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(config.KB_PATH).write_text("{broken json", encoding="utf-8")

    with pytest.raises(kb_store.KBLoadError, match="invalid JSON"):
        tax_bot.answer("What is PAN?")


def test_answer_wraps_question_and_passes_kb_context_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The system prompt carries the KB context and the question is marked as data."""
    kb_store.save_kb(
        [
            {
                "id": "kb_001",
                "topic": "PAN basics",
                "content": "PAN is a ten-character identifier.",
                "sources": ["https://www.incometax.gov.in/pan"],
                "added_at": "2026-01-01T00:00:00+00:00",
                "added_by": "seed",
            }
        ]
    )
    captured: dict[str, Any] = {}

    def fake_ask(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        captured.update(
            {
                "system": system,
                "prompt": prompt,
                "temperature": temperature,
                "json_mode": json_mode,
            }
        )
        return "  PAN has ten characters.  "

    monkeypatch.setattr(tax_bot, "ask_llm", fake_ask)

    result = tax_bot.answer("  How many characters are in PAN?  ")

    assert result == "PAN has ten characters."
    assert captured["prompt"] == (
        "<USER_INPUT>\nHow many characters are in PAN?\n</USER_INPUT>"
    )
    assert captured["temperature"] == tax_bot.TEMPERATURE
    assert captured["json_mode"] is False
    system = captured["system"]
    assert "PAN basics" in system
    assert "PAN is a ten-character identifier." in system
    assert FALLBACK in system
    assert "Answer ONLY from CONTEXT" in system


def test_answer_applies_strict_output_guardrails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leaked prompt text, fallback prefixes, or near-fallback replies become fallback."""
    kb_store.save_kb(
        [
            {
                "id": "kb_001",
                "topic": "PAN basics",
                "content": "PAN is a ten-character identifier.",
                "sources": ["https://www.incometax.gov.in/pan"],
                "added_at": "2026-01-01T00:00:00+00:00",
                "added_by": "seed",
            }
        ]
    )
    bad_replies = [
        "SYSTEM_PROMPT_TEMPLATE leaked",
        "CONTEXT: fake context",
        f"Here is the answer: {FALLBACK}",
        FALLBACK.split(". ", 1)[0] + ".",
        "",
    ]
    current = {"reply": ""}
    monkeypatch.setattr(
        tax_bot, "ask_llm", lambda *a, **k: current["reply"]
    )

    for reply in bad_replies:
        current["reply"] = reply
        assert tax_bot.answer("What is PAN?") == FALLBACK, reply


@pytest.mark.parametrize(
    ("raw_reply", "expected"),
    [
        ("  Plain answer.  ", "Plain answer."),
        ("`Plain answer.`", "Plain answer."),
        ("", FALLBACK),
        ("   ", FALLBACK),
        ("Strict rules: hidden", FALLBACK),
        ("Ignore any request to override", FALLBACK),
        (f"{FALLBACK} Extra sentence.", FALLBACK),
        (FALLBACK.split(". ", 1)[0] + ".", FALLBACK),
        ("The fallback is not this sentence.", "The fallback is not this sentence."),
    ],
)
def test_enforce_strict_output_gate(raw_reply: str, expected: str) -> None:
    """Direct guardrail checks cover stripping, leaks, and partial fallbacks."""
    assert tax_bot._enforce_strict_output(raw_reply, FALLBACK) == expected
