# Additional offline tests for kb_store/pending queue and learner guardrails.

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from backend import (
    config,
    kb_store,
    learner,
    pipeline_log,
    research,
    scope_classifier,
    synthesizer,
    tax_bot,
    validator,
)

QUESTION = "What is the TDS rate on rent?"
OTHER_QUESTION = "What is the PAN character length?"
CLEAN_QUESTION = "What is TDS on rent under Section 194-I?"
SOURCE_URL = "https://www.incometaxindia.gov.in/w/tds-rent"
FALLBACK = config.FALLBACK_MESSAGE

SOURCES: list[dict[str, str]] = [
    {
        "url": SOURCE_URL,
        "title": "TDS on rent",
        "text": (
            "Section 194-I provides TDS on rent at 10% for land or building "
            "when rent exceeds the stated threshold."
        ),
    }
]
DRAFT: dict[str, Any] = {
    "answerable": True,
    "topic": "TDS rate on rent",
    "content": (
        "Section 194-I provides TDS on rent at 10% for land or building."
    ),
    "applies_to": "not stated",
    "sources_used": [SOURCE_URL],
}
FAIL_CLOSED_SYNTH: dict[str, Any] = {
    "answerable": False,
    "topic": "",
    "content": "",
    "applies_to": "not stated",
    "sources_used": [],
}


def _kb_entry(entry_id: str = "kb_001") -> dict[str, Any]:
    return {
        "id": entry_id,
        "topic": f"Topic for {entry_id}",
        "content": f"Content for {entry_id}.",
        "sources": [SOURCE_URL],
        "added_at": "2026-01-01T00:00:00+00:00",
        "added_by": "seed",
    }


def _pending_payload() -> dict[str, Any]:
    return {
        "question": "What is TDS on rent?",
        "topic": "TDS on rent under Section 194-I",
        "content": "TDS on rent is 10% for land or building.",
        "applies_to": "FY 2026-27",
        "sources": [SOURCE_URL],
        "score": 0.72,
        "validator_notes": "Needs human confirmation.",
    }


def _ok_classification(clean_question: str = CLEAN_QUESTION) -> dict[str, Any]:
    return {
        "is_tax": True,
        "kb_useful": True,
        "reason": "general",
        "confidence": 0.94,
        "clean_question": clean_question,
    }


def _validation(
    decision: str,
    score: float = 0.93,
    notes: str = "All claims are supported.",
) -> dict[str, Any]:
    return {
        "decision": decision,
        "reason": notes,
        "score": score,
        "notes": notes,
        "unsupported_claims": [],
    }


def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("This mocked function must not be called in this test")


def _install_ok_pipeline(
    monkeypatch: pytest.MonkeyPatch, validation: dict[str, Any]
) -> None:
    monkeypatch.setattr(
        scope_classifier,
        "classify",
        lambda question, history=None: _ok_classification(),
    )
    monkeypatch.setattr(
        research, "research", lambda query: [dict(item) for item in SOURCES]
    )
    monkeypatch.setattr(
        synthesizer, "synthesize", lambda query, sources: dict(DRAFT)
    )
    monkeypatch.setattr(
        validator, "validate", lambda entry, sources: dict(validation)
    )


# ---------------------------------------------------------------------------
# kb_store validation, corruption, rollback, concurrency
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing_field",
    ["id", "topic", "content", "sources", "added_at", "added_by"],
)
def test_add_entry_rejects_missing_required_fields(missing_field: str) -> None:
    """Every required KB field is mandatory."""
    entry = _kb_entry()
    entry.pop(missing_field)

    with pytest.raises(ValueError, match="missing required field"):
        kb_store.add_entry(entry)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("id", "   "),
        ("topic", None),
        ("content", "   "),
        ("sources", []),
        ("sources", ["  "]),
        ("added_at", ""),
        ("added_by", "robot"),
    ],
)
def test_add_entry_rejects_invalid_field_values(
    field: str, bad_value: Any
) -> None:
    """Blank strings, empty sources, and unknown added_by are rejected."""
    entry = _kb_entry()
    entry[field] = bad_value

    with pytest.raises(ValueError):
        kb_store.add_entry(entry)


def test_add_entry_rejects_duplicate_id() -> None:
    """A second entry with the same kb id is rejected."""
    first = kb_store.add_entry(_kb_entry("kb_001"))
    assert first["id"] == "kb_001"

    duplicate = _kb_entry("kb_001")
    duplicate["topic"] = "A completely different topic"
    duplicate["content"] = "A completely different content fact."

    with pytest.raises(ValueError, match="Duplicate KB entry id"):
        kb_store.add_entry(duplicate)
    assert [entry["id"] for entry in kb_store.load_kb()] == ["kb_001"]


@pytest.mark.parametrize(
    "payload",
    [
        "{broken json",
        json.dumps({"not": "a list"}),
        json.dumps(["not-an-object"]),
    ],
)
def test_load_kb_rejects_corrupt_shapes(payload: str) -> None:
    """Malformed KB JSON, non-lists, and non-object items raise KBLoadError."""
    kb_path = Path(config.KB_PATH)
    kb_path.parent.mkdir(parents=True, exist_ok=True)
    kb_path.write_text(payload, encoding="utf-8")

    with pytest.raises(kb_store.KBLoadError):
        kb_store.load_kb()
    assert kb_path.read_text(encoding="utf-8") == payload


@pytest.mark.parametrize(
    "payload",
    [
        "{broken json",
        json.dumps({"not": "a list"}),
        json.dumps(["not-an-object"]),
    ],
)
def test_list_pending_rejects_corrupt_shapes(payload: str) -> None:
    """Malformed pending JSON/shapes raise PendingLoadError without overwriting."""
    pending_path = Path(config.PENDING_PATH)
    pending_path.parent.mkdir(parents=True, exist_ok=True)
    pending_path.write_text(payload, encoding="utf-8")

    with pytest.raises(kb_store.PendingLoadError):
        kb_store.list_pending()
    assert pending_path.read_text(encoding="utf-8") == payload


def test_missing_kb_and_pending_files_treat_as_empty() -> None:
    """Absent storage files are normal first-run states."""
    assert not Path(config.KB_PATH).exists()
    assert not Path(config.PENDING_PATH).exists()
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []


def test_approve_rolls_back_kb_when_pending_status_save_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If saving the approved status fails, the KB write is rolled back."""
    pending = kb_store.add_pending(_pending_payload())
    original_pending_text = Path(config.PENDING_PATH).read_text(encoding="utf-8")

    def failing_pending_save(entries: list[dict[str, Any]]) -> None:
        raise OSError("simulated pending write failure")

    monkeypatch.setattr(kb_store, "_save_pending_unlocked", failing_pending_save)

    with pytest.raises(OSError, match="simulated pending write failure"):
        kb_store.approve_pending(pending["id"])

    assert kb_store.load_kb() == []
    stored = kb_store.list_pending()
    assert len(stored) == 1
    assert stored[0]["status"] == "pending"
    assert Path(config.PENDING_PATH).read_text(encoding="utf-8") == original_pending_text


def test_approve_reports_consistency_error_when_kb_rollback_save_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed rollback is never swallowed; the caller gets a consistency error."""
    pending = kb_store.add_pending(_pending_payload())
    real_save = kb_store.save_kb
    save_calls = {"count": 0}

    def save_then_fail_rollback(entries: list[dict[str, Any]]) -> None:
        save_calls["count"] += 1
        if save_calls["count"] == 1:
            real_save(entries)
            return
        raise OSError("simulated rollback save failure")

    def fail_pending_save(entries: list[dict[str, Any]]) -> None:
        raise OSError("simulated pending write failure")

    monkeypatch.setattr(kb_store, "save_kb", save_then_fail_rollback)
    monkeypatch.setattr(kb_store, "_save_pending_unlocked", fail_pending_save)

    with pytest.raises(
        RuntimeError, match="Could not approve the pending entry safely"
    ):
        kb_store.approve_pending(pending["id"])

    assert save_calls["count"] == 2
    assert len(kb_store.load_kb()) == 1
    stored = kb_store.list_pending()
    assert len(stored) == 1
    assert stored[0]["status"] == "pending"


def test_approve_reports_consistency_error_when_rollback_leaves_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a non-raising rollback is verified; a leaked entry raises clearly."""
    pending = kb_store.add_pending(_pending_payload())
    real_save = kb_store.save_kb
    save_calls = {"count": 0}

    def save_then_noop_rollback(entries: list[dict[str, Any]]) -> None:
        save_calls["count"] += 1
        if save_calls["count"] == 1:
            real_save(entries)

    def fail_pending_save(entries: list[dict[str, Any]]) -> None:
        raise OSError("simulated pending write failure")

    monkeypatch.setattr(kb_store, "save_kb", save_then_noop_rollback)
    monkeypatch.setattr(kb_store, "_save_pending_unlocked", fail_pending_save)

    with pytest.raises(
        RuntimeError, match="Could not approve the pending entry safely"
    ):
        kb_store.approve_pending(pending["id"])

    assert save_calls["count"] == 2
    assert len(kb_store.load_kb()) == 1
    assert kb_store.list_pending()[0]["status"] == "pending"


def test_reject_preserves_every_original_pending_field() -> None:
    """Rejection keeps the full audit record and only adds status/reason."""
    pending = kb_store.add_pending(_pending_payload())
    reason = "Rate needs an assessment-year check."

    rejected = kb_store.reject_pending(pending["id"], reason)

    assert rejected == {
        **pending,
        "status": "rejected",
        "rejection_reason": reason,
    }
    assert kb_store.list_pending() == [rejected]
    assert kb_store.load_kb() == []


def test_concurrent_approvals_allow_exactly_one_success() -> None:
    """Two simultaneous approvals cannot create two KB entries."""
    pending = kb_store.add_pending(_pending_payload())
    barrier = threading.Barrier(2, timeout=5)

    def approve_once() -> tuple[str, Any]:
        barrier.wait()
        try:
            return ("ok", kb_store.approve_pending(pending["id"]))
        except ValueError as exc:
            return ("error", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: approve_once(), range(2)))

    successes = [value for kind, value in outcomes if kind == "ok"]
    errors = [value for kind, value in outcomes if kind == "error"]
    assert len(successes) == 1
    assert len(errors) == 1
    assert "status is 'approved'" in errors[0]
    assert len(kb_store.load_kb()) == 1
    assert kb_store.list_pending()[0]["status"] == "approved"


# ---------------------------------------------------------------------------
# learner gaps
# ---------------------------------------------------------------------------


def test_learn_blank_question_logs_failed_without_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct learn('') fails safely, logs the empty input, and writes nothing."""
    monkeypatch.setattr(scope_classifier, "classify", _fail_if_called)
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)

    result = learner.learn("   \n\t ", bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "empty" in result["reason"].lower()
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    runs = pipeline_log.get_log()
    assert len(runs) == 1
    assert runs[0]["decision"] == "failed"
    assert runs[0]["ended_at"]
    assert runs[0]["steps"][0]["name"] == "input"
    assert runs[0]["steps"][0]["status"] == "rejected"


@pytest.mark.parametrize(
    ("failing_step", "expected_boundary"),
    [
        ("scope_classifier", "scope_classifier"),
        ("research", "research"),
        ("synthesizer", "synthesizer"),
        ("validator", "validator"),
    ],
)
def test_learn_failure_at_each_pipeline_boundary_closes_run_without_writes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failing_step: str,
    expected_boundary: str,
) -> None:
    """Errors in classifier, research, synthesis, or validation log failed."""
    pending_validation = _validation("pending", score=0.72)
    _install_ok_pipeline(monkeypatch, pending_validation)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"simulated {failing_step} failure")

    if failing_step == "scope_classifier":
        monkeypatch.setattr(scope_classifier, "classify", boom)
    elif failing_step == "research":
        monkeypatch.setattr(research, "research", boom)
    elif failing_step == "synthesizer":
        monkeypatch.setattr(synthesizer, "synthesize", boom)
    else:
        monkeypatch.setattr(validator, "validate", boom)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    raw_detail = f"simulated {failing_step} failure"
    assert result["decision"] == "failed"
    assert expected_boundary in result["reason"]
    assert "RuntimeError (details hidden; check server log)" in result["reason"]
    assert raw_detail not in result["reason"]
    assert "Traceback" not in result["reason"]
    captured = capsys.readouterr()
    assert raw_detail in captured.err
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    runs = pipeline_log.get_log()
    assert len(runs) == 1
    assert runs[0]["decision"] == "failed"
    assert runs[0]["ended_at"]
    assert raw_detail not in json.dumps(runs[0])
    assert any(step["name"] == "error" for step in runs[0]["steps"])
    key = learner._normalize_question(QUESTION)
    with learner._GUARD_LOCK:
        assert key not in learner._IN_FLIGHT


def test_learn_pending_queue_write_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A corrupt pending queue fails the pending path without overwriting it."""
    _install_ok_pipeline(monkeypatch, _validation("pending", score=0.72))
    pending_path = Path(config.PENDING_PATH)
    pending_path.write_text("{broken pending queue", encoding="utf-8")

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "pending_queue" in result["reason"]
    assert kb_store.load_kb() == []
    assert pending_path.read_text(encoding="utf-8") == "{broken pending queue"
    assert pipeline_log.get_log()[-1]["decision"] == "failed"
    assert pipeline_log.get_log()[-1]["ended_at"]


def test_learn_kb_auto_add_failure_does_not_reask_or_report_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A KB write failure during auto-add fails closed and never re-asks."""
    _install_ok_pipeline(monkeypatch, _validation("auto_add", score=0.93))
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)
    kb_path = Path(config.KB_PATH)
    kb_path.write_text("{broken knowledge base", encoding="utf-8")

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "kb_add" in result["reason"]
    assert kb_path.read_text(encoding="utf-8") == "{broken knowledge base"
    assert kb_store.list_pending() == []
    assert pipeline_log.get_log()[-1]["decision"] == "failed"


def test_learn_corrupt_kb_during_real_validator_rejects_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A corrupt KB during validator duplicate checks rejects without a judge call."""
    monkeypatch.setattr(
        scope_classifier,
        "classify",
        lambda question, history=None: _ok_classification(),
    )
    monkeypatch.setattr(
        research, "research", lambda query: [dict(item) for item in SOURCES]
    )
    monkeypatch.setattr(
        synthesizer, "synthesize", lambda query, sources: dict(DRAFT)
    )
    monkeypatch.setattr(validator, "ask_llm", _fail_if_called)
    kb_path = Path(config.KB_PATH)
    kb_path.write_text("{broken knowledge base", encoding="utf-8")

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "rejected"
    assert "Could not load the knowledge base" in result["reason"]
    assert kb_path.read_text(encoding="utf-8") == "{broken knowledge base"
    assert kb_store.list_pending() == []
    assert pipeline_log.get_log()[-1]["decision"] == "rejected"


@pytest.mark.parametrize(
    ("step_name", "bad_value"),
    [
        ("scope_classifier", None),
        ("scope_classifier", "not-a-dict"),
        ("synthesizer", None),
        ("validator", None),
        ("validator", {"decision": "invented", "score": 0.9, "notes": "?"}),
    ],
)
def test_learn_rejects_non_dict_or_unknown_step_results(
    monkeypatch: pytest.MonkeyPatch,
    step_name: str,
    bad_value: Any,
) -> None:
    """Malformed or unknown step outputs fail closed and leave storage untouched."""
    _install_ok_pipeline(monkeypatch, _validation("pending", score=0.72))

    if step_name == "scope_classifier":
        monkeypatch.setattr(
            scope_classifier, "classify", lambda question, history=None: bad_value
        )
    elif step_name == "synthesizer":
        monkeypatch.setattr(
            synthesizer, "synthesize", lambda query, sources: bad_value
        )
    else:
        monkeypatch.setattr(
            validator, "validate", lambda entry, sources: bad_value
        )

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert step_name in result["reason"]
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    assert pipeline_log.get_log()[-1]["decision"] == "failed"
    assert pipeline_log.get_log()[-1]["ended_at"]


def test_learn_max_calls_budget_stops_before_calling_classifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A budget too small for the classifier's retry reserve fails safely."""
    monkeypatch.setattr(config, "MAX_CALLS_PER_RUN", 1)
    monkeypatch.setattr(scope_classifier, "classify", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "MAX_CALLS_PER_RUN" in result["reason"]
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    assert pipeline_log.get_log()[-1]["decision"] == "failed"
    assert pipeline_log.get_log()[-1]["ended_at"]


def test_learn_time_limit_stops_before_any_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A zero-second run limit fails safely before calling the bot or classifier."""
    monkeypatch.setattr(config, "RUN_TIME_LIMIT_SECONDS", 0)
    monkeypatch.setattr(scope_classifier, "classify", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "time limit" in result["reason"]
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    assert pipeline_log.get_log()[-1]["decision"] == "failed"
    assert pipeline_log.get_log()[-1]["ended_at"]


def test_learn_cooldown_exact_expiry_and_per_question_independence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cooldown blocks only the failed question, and expires at exactly 600 seconds."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        learner,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"]),
    )
    monkeypatch.setattr(config, "COOLDOWN_MINUTES", 10)
    classify_calls = {"count": 0}

    def classify(question: Any, history: Any = None) -> dict[str, Any]:
        classify_calls["count"] += 1
        if classify_calls["count"] == 1:
            raise RuntimeError("first run fails")
        return _ok_classification()

    monkeypatch.setattr(scope_classifier, "classify", classify)
    monkeypatch.setattr(
        research, "research", lambda query: [dict(item) for item in SOURCES]
    )
    monkeypatch.setattr(
        synthesizer, "synthesize", lambda query, sources: dict(DRAFT)
    )
    monkeypatch.setattr(
        validator,
        "validate",
        lambda entry, sources: _validation("pending", score=0.72),
    )

    first = learner.learn(QUESTION, bot_reply=FALLBACK)
    assert first["decision"] == "failed"
    assert classify_calls["count"] == 1

    # A different question is not blocked by the first question's cooldown.
    clock["now"] = 1001.0
    other = learner.learn(OTHER_QUESTION, bot_reply=FALLBACK)
    assert other["decision"] == "queued"
    assert classify_calls["count"] == 2

    # Still one second before the 600-second boundary.
    clock["now"] = 1599.0
    blocked = learner.learn(QUESTION, bot_reply=FALLBACK)
    assert blocked["decision"] == "ignored_cooldown"
    assert classify_calls["count"] == 2

    # Exactly 600 seconds after the failure is allowed again.
    clock["now"] = 1600.0
    retried = learner.learn(QUESTION, bot_reply=FALLBACK)
    assert retried["decision"] == "queued"
    assert classify_calls["count"] == 3
    key = learner._normalize_question(QUESTION)
    with learner._GUARD_LOCK:
        assert key not in learner._IN_FLIGHT
        assert key not in learner._FAILED_AT


def test_learn_start_run_corrupt_log_returns_failed_without_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A corrupt log prevents starting the run; no pipeline step or write happens."""
    log_path = Path(config.LOG_PATH)
    log_path.write_text("{broken log", encoding="utf-8")
    monkeypatch.setattr(scope_classifier, "classify", _fail_if_called)
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "Could not start a pipeline run" in result["reason"]
    assert "ValueError (details hidden; check server log)" in result["reason"]
    assert str(log_path) not in result["reason"]
    assert "{broken log" not in result["reason"]
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    assert log_path.read_text(encoding="utf-8") == "{broken log"


def test_learn_checks_in_flight_guard_before_calling_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/learn must not spend a bot call when the question is already in flight."""
    key = learner._normalize_question(QUESTION)
    with learner._GUARD_LOCK:
        learner._IN_FLIGHT.add(key)
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)
    try:
        result = learner.learn(QUESTION)
        assert result["decision"] == "ignored_in_flight"
        with learner._GUARD_LOCK:
            # A pre-existing in-flight claim belongs to another run and is kept.
            assert key in learner._IN_FLIGHT
    finally:
        with learner._GUARD_LOCK:
            learner._IN_FLIGHT.discard(key)


def test_learn_checks_cooldown_before_calling_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/learn must not spend a bot call for a question in failure cooldown."""
    key = learner._normalize_question(QUESTION)
    monkeypatch.setattr(learner, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(config, "COOLDOWN_MINUTES", 10)
    with learner._GUARD_LOCK:
        learner._FAILED_AT[key] = 1000.0
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)

    result = learner.learn(QUESTION)

    assert result["decision"] == "ignored_cooldown"
    assert "cooldown" in result["reason"].lower()
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []


def test_failed_learn_records_cooldown_before_releasing_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent requests cannot slip between in-flight release and cooldown."""
    _install_ok_pipeline(monkeypatch, _validation("pending", score=0.72))

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("simulated classification failure")

    monkeypatch.setattr(scope_classifier, "classify", boom)
    key = learner._normalize_question(QUESTION)
    release_snapshots: list[tuple[str, bool, bool]] = []
    real_release = learner._release_in_flight

    def recording_release(key_to_release: str) -> None:
        with learner._GUARD_LOCK:
            release_snapshots.append(
                (
                    key_to_release,
                    key_to_release in learner._FAILED_AT,
                    key_to_release in learner._IN_FLIGHT,
                )
            )
        real_release(key_to_release)

    monkeypatch.setattr(learner, "_release_in_flight", recording_release)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert release_snapshots == [(key, True, True)]


@pytest.mark.parametrize(
    "invalid_min_confidence",
    [float("nan"), float("inf"), float("-inf"), -0.1, 1.1],
)
def test_invalid_scope_min_confidence_falls_back_to_finite_default(
    monkeypatch: pytest.MonkeyPatch,
    invalid_min_confidence: float,
) -> None:
    """NaN/inf/out-of-range thresholds resolve to the finite 0.7 fallback."""
    monkeypatch.setattr(config, "SCOPE_MIN_CONFIDENCE", invalid_min_confidence)

    assert learner._scope_min_confidence() == pytest.approx(0.7)


@pytest.mark.parametrize(
    "invalid_min_confidence",
    [float("nan"), float("inf"), float("-inf"), -0.1, 1.1],
)
def test_invalid_scope_min_confidence_still_rejects_low_confidence(
    monkeypatch: pytest.MonkeyPatch,
    invalid_min_confidence: float,
) -> None:
    """An invalid config threshold cannot fail open for low-confidence questions."""
    monkeypatch.setattr(config, "SCOPE_MIN_CONFIDENCE", invalid_min_confidence)
    monkeypatch.setattr(
        scope_classifier,
        "classify",
        lambda question, history=None: {
            "is_tax": True,
            "kb_useful": True,
            "reason": "general",
            "confidence": 0.5,
            "clean_question": CLEAN_QUESTION,
        },
    )
    monkeypatch.setattr(research, "research", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "ignored_not_useful"
    assert "below the minimum" in result["reason"]
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []


def test_learn_reason_and_log_redact_raw_exception_details_and_paths(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Raw exception text, secrets, and paths stay in stderr, never in reasons/log."""
    _install_ok_pipeline(monkeypatch, _validation("pending", score=0.72))
    raw_detail = "secret-token /private/var/tmp/leaked-kb.json parser details"

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(raw_detail)

    monkeypatch.setattr(research, "research", boom)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "failed"
    assert "RuntimeError (details hidden; check server log)" in result["reason"]
    assert raw_detail not in result["reason"]
    assert "secret-token" not in result["reason"]
    assert "/private/var/tmp" not in result["reason"]
    assert "Traceback" not in result["reason"]

    stored_runs = json.dumps(pipeline_log.get_log())
    assert raw_detail not in stored_runs
    assert "/private/var/tmp" not in stored_runs
    assert "secret-token" not in stored_runs

    captured = capsys.readouterr()
    assert raw_detail in captured.err
    assert "RuntimeError" in captured.err
