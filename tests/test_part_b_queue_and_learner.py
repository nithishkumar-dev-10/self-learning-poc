# Offline tests for Part B Step 7 (pending/KB queue) and Step 8 (learner.py).
# Storage uses the conftest temporary files; all AI/web modules are monkeypatched.

import threading
import types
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

FALLBACK = config.FALLBACK_MESSAGE
QUESTION = "What is the TDS rate on rent?"
CLEAN_QUESTION = "What is TDS on rent under the Income-tax Act?"
SOURCE_URL = "https://www.incometaxindia.gov.in/w/tds-rent"
SOURCES: list[dict[str, str]] = [
    {
        "url": SOURCE_URL,
        "title": "TDS on rent",
        "text": "TDS on rent is 10% for land or building under Section 194-I.",
    }
]
DRAFT: dict[str, Any] = {
    "answerable": True,
    "topic": "TDS rate on rent",
    "content": "TDS on rent is 10% for land or building under Section 194-I.",
    "applies_to": "not stated",
    "sources_used": [SOURCE_URL],
}


def _ok_classification(clean_question: str = CLEAN_QUESTION) -> dict[str, Any]:
    """Return a classifier result that says the question is tax and useful."""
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
    unsupported_claims: list[str] | None = None,
) -> dict[str, Any]:
    """Return a validator result in the fixed shape."""
    return {
        "decision": decision,
        "reason": notes,
        "score": score,
        "notes": notes,
        "unsupported_claims": unsupported_claims or [],
    }


def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
    """Raise if a step that should have been skipped is called."""
    raise AssertionError("This mocked step must not be called in this test")


def _patch_up_to_validator(
    monkeypatch: pytest.MonkeyPatch,
    validation: dict[str, Any],
) -> dict[str, Any]:
    """Patch classify/research/synthesize/validate to reach the validator layer."""
    seen: dict[str, Any] = {
        "classify_calls": [],
        "research_calls": [],
        "synthesize_calls": [],
        "validate_calls": [],
    }

    def fake_classify(question: Any, history: Any = None) -> dict[str, Any]:
        seen["classify_calls"].append((question, history))
        return _ok_classification()

    def fake_research(query: str) -> list[dict[str, str]]:
        seen["research_calls"].append(query)
        return [dict(item) for item in SOURCES]

    def fake_synthesize(query: str, sources: list[dict[str, str]]) -> dict[str, Any]:
        seen["synthesize_calls"].append((query, sources))
        return dict(DRAFT)

    def fake_validate(entry: dict[str, Any], sources: list[dict[str, str]]) -> dict[str, Any]:
        seen["validate_calls"].append((entry, sources))
        return dict(validation)

    monkeypatch.setattr(scope_classifier, "classify", fake_classify)
    monkeypatch.setattr(research, "research", fake_research)
    monkeypatch.setattr(synthesizer, "synthesize", fake_synthesize)
    monkeypatch.setattr(validator, "validate", fake_validate)
    return seen


# ---------------------------------------------------------------------------
# Queue tests (kb_store.py)
# ---------------------------------------------------------------------------


def test_add_auto_entry_stores_metadata_and_rejects_duplicates() -> None:
    """Auto-added KB entries store metadata and block duplicate topic/content."""
    saved = kb_store.add_auto_entry(
        {
            "topic": "TDS on rent",
            "content": "TDS on rent is 10% for land or building.",
            "sources_used": [SOURCE_URL],
        },
        score=0.91,
        applies_to="FY 2026-27",
    )

    assert saved["id"] == "kb_001"
    assert saved["topic"] == "TDS on rent"
    assert saved["content"] == "TDS on rent is 10% for land or building."
    assert saved["sources"] == [SOURCE_URL]
    assert saved["added_by"] == "auto"
    assert saved["score"] == 0.91
    assert saved["applies_to"] == "FY 2026-27"
    assert saved["added_at"]
    assert kb_store.load_kb() == [saved]

    with pytest.raises(ValueError, match="Duplicate topic"):
        kb_store.add_auto_entry(
            {
                "topic": "  tds ON rent! ",
                "content": "Different content wording.",
                "sources": [SOURCE_URL],
            },
            score=0.9,
        )

    with pytest.raises(ValueError, match="Duplicate content"):
        kb_store.add_auto_entry(
            {
                "topic": "A different topic title",
                "content": "TDS on rent is 10% for land or building.",
                "sources": [SOURCE_URL],
            },
            score=0.9,
        )

    assert len(kb_store.load_kb()) == 1


def test_add_pending_then_approve_once_moves_entry_to_kb_as_human() -> None:
    """Approval creates one human KB entry, keeps the queue row, and blocks a second approval."""
    pending = kb_store.add_pending(
        {
            "question": "What is TDS on rent?",
            "topic": "TDS on rent under Section 194-I",
            "content": "TDS on rent is 10% for land or building.",
            "applies_to": "FY 2026-27",
            "sources": [SOURCE_URL],
            "score": 0.72,
            "validator_notes": "Needs a human to confirm the rate.",
        }
    )

    assert pending["id"] == "pend_001"
    assert pending["status"] == "pending"
    assert pending["question"] == "What is TDS on rent?"
    assert pending["score"] == 0.72
    assert pending["validator_notes"] == "Needs a human to confirm the rate."
    assert pending["created_at"]
    assert kb_store.list_pending() == [pending]
    assert kb_store.load_kb() == []

    approved = kb_store.approve_pending(pending["id"])

    assert approved["id"] == "kb_001"
    assert approved["added_by"] == "human"
    assert approved["topic"] == pending["topic"]
    assert approved["content"] == pending["content"]
    assert approved["sources"] == [SOURCE_URL]
    assert approved["applies_to"] == "FY 2026-27"
    assert approved["added_at"]
    assert kb_store.load_kb() == [approved]

    queue_after = kb_store.list_pending()
    assert len(queue_after) == 1
    assert queue_after[0]["id"] == "pend_001"
    assert queue_after[0]["status"] == "approved"

    # A second approval must fail and must not add another KB entry.
    with pytest.raises(ValueError, match="status is 'approved'"):
        kb_store.approve_pending(pending["id"])
    assert len(kb_store.load_kb()) == 1
    assert kb_store.list_pending()[0]["status"] == "approved"


def test_reject_pending_keeps_item_for_audit_and_blocks_later_approval() -> None:
    """Rejected items stay permanently in the queue and cannot be approved later."""
    pending_one = kb_store.add_pending(
        {
            "question": "First review question?",
            "topic": "First rejected topic",
            "content": "First pending content.",
            "sources": [SOURCE_URL],
            "score": 0.65,
            "validator_notes": "Unsupported sentence.",
        }
    )
    rejected = kb_store.reject_pending(pending_one["id"], "Wrong rate for this period.")

    assert rejected["id"] == pending_one["id"]
    assert rejected["status"] == "rejected"
    assert rejected["rejection_reason"] == "Wrong rate for this period."
    kept = kb_store.list_pending()
    assert len(kept) == 1
    assert kept[0]["status"] == "rejected"
    assert kb_store.load_kb() == []

    with pytest.raises(ValueError, match="status is 'rejected'"):
        kb_store.approve_pending(pending_one["id"])
    with pytest.raises(ValueError, match="status is 'rejected'"):
        kb_store.reject_pending(pending_one["id"])

    # A rejection without a reason is kept but has no rejection_reason field.
    pending_two = kb_store.add_pending(
        {
            "question": "Second review question?",
            "topic": "Second rejected topic",
            "content": "Second pending content.",
            "sources": [SOURCE_URL],
            "score": 0.68,
        }
    )
    rejected_without_reason = kb_store.reject_pending(pending_two["id"])
    assert rejected_without_reason["status"] == "rejected"
    assert "rejection_reason" not in rejected_without_reason

    all_items = kb_store.list_pending()
    assert [item["id"] for item in all_items] == ["pend_001", "pend_002"]
    assert [item["status"] for item in all_items] == ["rejected", "rejected"]


def test_approve_and_reject_missing_pending_id_raise_clear_errors() -> None:
    """Missing review ids give a clear not-found ValueError instead of crashing."""
    with pytest.raises(ValueError, match="was not found"):
        kb_store.approve_pending("pend_missing")
    with pytest.raises(ValueError, match="was not found"):
        kb_store.reject_pending("pend_missing")


# ---------------------------------------------------------------------------
# Learner tests (learner.py)
# ---------------------------------------------------------------------------


def test_learn_non_gap_reply_stops_at_gap_detector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A normal bot answer skips all learning steps and logs a finished run."""
    monkeypatch.setattr(scope_classifier, "classify", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply="TDS on rent is 10%.")

    assert result == {
        "decision": "not_gap",
        "reason": "The bot reply was not the fallback message, so learning was skipped.",
        "new_answer": None,
        "resolved": False,
    }
    runs = pipeline_log.get_log()
    assert len(runs) == 1
    assert runs[0]["question"] == QUESTION
    assert runs[0]["decision"] == "not_gap"
    assert runs[0]["ended_at"]
    assert [step["name"] for step in runs[0]["steps"]] == ["gap_detector"]


def test_learn_non_tax_gap_is_ignored_before_research(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fallback reply for a non-tax question ends as ignored_not_tax."""
    monkeypatch.setattr(
        scope_classifier,
        "classify",
        lambda question, history=None: {
            "is_tax": False,
            "kb_useful": False,
            "reason": "not_tax",
            "confidence": 0.0,
            "clean_question": question,
        },
    )
    monkeypatch.setattr(research, "research", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "ignored_not_tax"
    assert "not about tax" in result["reason"]
    assert result["new_answer"] is None
    assert result["resolved"] is False
    run = pipeline_log.get_log()[-1]
    assert run["decision"] == "ignored_not_tax"
    assert run["ended_at"]


@pytest.mark.parametrize(
    ("classification", "expected_reason_part"),
    [
        (
            {
                "is_tax": True,
                "kb_useful": False,
                "reason": "personal",
                "confidence": 0.95,
                "clean_question": "How much tax do I pay?",
            },
            "not useful",
        ),
        (
            {
                "is_tax": True,
                "kb_useful": True,
                "reason": "general",
                "confidence": 0.69,
                "clean_question": "What is TDS on rent?",
            },
            "below the minimum",
        ),
    ],
)
def test_learn_ignores_not_useful_or_low_confidence_questions(
    monkeypatch: pytest.MonkeyPatch,
    classification: dict[str, Any],
    expected_reason_part: str,
) -> None:
    """kb_useful=False or confidence below 0.7 stops before any research."""
    monkeypatch.setattr(
        scope_classifier, "classify", lambda question, history=None: dict(classification)
    )
    monkeypatch.setattr(research, "research", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "ignored_not_useful"
    assert expected_reason_part in result["reason"]
    assert pipeline_log.get_log()[-1]["decision"] == "ignored_not_useful"


def test_learn_stops_with_no_sources_when_research_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty research returns no_sources without calling the synthesizer."""
    monkeypatch.setattr(scope_classifier, "classify", lambda q, history=None: _ok_classification())
    monkeypatch.setattr(research, "research", lambda query: [])
    monkeypatch.setattr(synthesizer, "synthesize", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "no_sources"
    assert "no usable trusted sources" in result["reason"]
    assert pipeline_log.get_log()[-1]["decision"] == "no_sources"


def test_learn_stops_with_no_sources_when_synthesis_is_not_answerable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unanswerable synthesis draft is not sent to the validator."""
    monkeypatch.setattr(scope_classifier, "classify", lambda q, history=None: _ok_classification())
    monkeypatch.setattr(research, "research", lambda query: [dict(item) for item in SOURCES])
    monkeypatch.setattr(synthesizer, "synthesize", lambda query, sources: dict(DRAFT, answerable=False, content=""))
    monkeypatch.setattr(validator, "validate", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "no_sources"
    assert "did not clearly answer" in result["reason"]
    assert pipeline_log.get_log()[-1]["decision"] == "no_sources"


def test_learn_pending_path_queues_for_review_and_does_not_reask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending validation result writes pending.json only and never re-asks."""
    validation = _validation(
        "pending",
        score=0.72,
        notes="Needs a human to confirm the wording.",
    )
    _patch_up_to_validator(monkeypatch, validation)
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "queued"
    assert "Queued for human review" in result["reason"]
    assert "Needs a human to confirm the wording." in result["reason"]
    assert result["new_answer"] is None
    assert result["resolved"] is False
    assert kb_store.load_kb() == []

    pending_items = kb_store.list_pending()
    assert len(pending_items) == 1
    pending = pending_items[0]
    assert pending["id"] == "pend_001"
    assert pending["question"] == CLEAN_QUESTION
    assert pending["topic"] == DRAFT["topic"]
    assert pending["content"] == DRAFT["content"]
    assert pending["sources"] == [SOURCE_URL]
    assert pending["score"] == 0.72
    assert pending["validator_notes"] == "Needs a human to confirm the wording."
    assert pending["status"] == "pending"


def test_learn_rejected_path_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rejected validation result leaves both KB and pending queue empty."""
    validation = _validation(
        "rejected",
        score=0.4,
        notes="Rule check failed: invented number.",
    )
    _patch_up_to_validator(monkeypatch, validation)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result == {
        "decision": "rejected",
        "reason": "Rule check failed: invented number.",
        "new_answer": None,
        "resolved": False,
    }
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    run = pipeline_log.get_log()[-1]
    assert run["decision"] == "rejected"
    assert run["ended_at"]


def test_learn_auto_add_writes_kb_and_reasks_bot_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-add saves metadata, re-asks with the raw question, and reports resolved."""
    seen: dict[str, Any] = {"tax_calls": []}
    history = [{"role": "user", "content": "Please explain rent TDS."}]

    def fake_classify(question: Any, history: Any = None) -> dict[str, Any]:
        seen["classify_question"] = question
        seen["classify_history"] = history
        return _ok_classification()

    def fake_research(query: str) -> list[dict[str, str]]:
        seen["research_query"] = query
        return [dict(item) for item in SOURCES]

    def fake_synthesize(query: str, sources: list[dict[str, str]]) -> dict[str, Any]:
        seen["synthesize_query"] = query
        seen["synthesize_sources"] = sources
        return dict(DRAFT)

    def fake_validate(entry: dict[str, Any], sources: list[dict[str, str]]) -> dict[str, Any]:
        seen["validate_entry"] = entry
        return _validation("auto_add", score=0.93, notes="Supported by official source.")

    resolved_answer = "TDS on rent is 10% for land or building under Section 194-I."

    def fake_tax_answer(question: str) -> str:
        seen["tax_calls"].append(question)
        return resolved_answer

    monkeypatch.setattr(scope_classifier, "classify", fake_classify)
    monkeypatch.setattr(research, "research", fake_research)
    monkeypatch.setattr(synthesizer, "synthesize", fake_synthesize)
    monkeypatch.setattr(validator, "validate", fake_validate)
    monkeypatch.setattr(tax_bot, "answer", fake_tax_answer)

    raw_input = f"  {QUESTION}  "
    result = learner.learn(raw_input, bot_reply=FALLBACK, history=history)

    assert result["decision"] == "added"
    assert result["resolved"] is True
    assert result["new_answer"] == resolved_answer
    assert "Added to the knowledge base" in result["reason"]

    # The re-ask uses the stripped raw question once; history goes to the classifier.
    assert seen["classify_question"] == QUESTION
    assert seen["classify_history"] == history
    assert seen["research_query"] == CLEAN_QUESTION
    assert seen["synthesize_query"] == CLEAN_QUESTION
    assert seen["synthesize_sources"] == SOURCES
    assert seen["validate_entry"] == DRAFT
    assert seen["tax_calls"] == [QUESTION]

    kb_entries = kb_store.load_kb()
    assert len(kb_entries) == 1
    added = kb_entries[0]
    assert added["id"] == "kb_001"
    assert added["topic"] == DRAFT["topic"]
    assert added["content"] == DRAFT["content"]
    assert added["sources"] == [SOURCE_URL]
    assert added["applies_to"] == "not stated"
    assert added["score"] == 0.93
    assert added["added_by"] == "auto"
    assert added["added_at"]
    assert kb_store.list_pending() == []

    run = pipeline_log.get_log()[-1]
    assert run["decision"] == "added"
    assert run["ended_at"]
    assert run["question"] == QUESTION
    step_names = {step["name"] for step in run["steps"]}
    assert {
        "gap_detector",
        "in_flight_guard",
        "cooldown_guard",
        "scope_classifier",
        "research",
        "synthesizer",
        "validator",
        "kb_add",
        "re_ask",
    }.issubset(step_names)


def test_learn_auto_add_reask_still_fallback_reports_unresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-add still succeeds when the re-asked bot repeats the fallback."""
    _patch_up_to_validator(monkeypatch, _validation("auto_add", score=0.91))
    monkeypatch.setattr(tax_bot, "answer", lambda question: FALLBACK)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "added"
    assert result["resolved"] is False
    assert result["new_answer"] == FALLBACK
    assert "still returned the fallback" in result["reason"]
    assert len(kb_store.load_kb()) == 1


def test_learn_auto_add_reask_exception_still_reports_added_without_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A re-ask failure after the KB write is reported as added but unresolved."""
    _patch_up_to_validator(monkeypatch, _validation("auto_add", score=0.91))

    def failing_tax_answer(question: str) -> str:
        raise RuntimeError("simulated bot outage")

    monkeypatch.setattr(tax_bot, "answer", failing_tax_answer)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result["decision"] == "added"
    assert result["resolved"] is False
    assert result["new_answer"] is None
    assert "re-asking the bot failed" in result["reason"]
    assert "RuntimeError" in result["reason"]
    assert len(kb_store.load_kb()) == 1
    run = pipeline_log.get_log()[-1]
    assert run["decision"] == "added"
    assert run["ended_at"]


def test_learn_in_flight_lock_blocks_parallel_duplicate_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second run for the same normalized question returns ignored_in_flight."""
    _patch_up_to_validator(monkeypatch, _validation("pending", score=0.72))
    started_event = threading.Event()
    release_event = threading.Event()
    classify_calls: list[str] = []

    def slow_classify(question: Any, history: Any = None) -> dict[str, Any]:
        classify_calls.append(question)
        started_event.set()
        if not release_event.wait(timeout=5):
            raise AssertionError("timed out waiting to release the first learning run")
        return _ok_classification()

    monkeypatch.setattr(scope_classifier, "classify", slow_classify)
    first_result: dict[str, Any] = {}

    def run_first() -> None:
        first_result.update(learner.learn(QUESTION, bot_reply=FALLBACK))

    worker = threading.Thread(target=run_first)
    worker.start()
    try:
        assert started_event.wait(timeout=5), "first run never reached classifier"
        # Different case, spacing and trailing punctuation normalize to the same key.
        second_result = learner.learn(f"  {QUESTION.upper()}!!  ", bot_reply=FALLBACK)
        assert second_result["decision"] == "ignored_in_flight"
        assert "already being learned" in second_result["reason"]
    finally:
        release_event.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert first_result["decision"] == "queued"
    assert classify_calls == [QUESTION]

    key = learner._normalize_question(QUESTION)
    with learner._GUARD_LOCK:
        assert key not in learner._IN_FLIGHT

    runs = pipeline_log.get_log()
    assert any(run["decision"] == "ignored_in_flight" and run["ended_at"] for run in runs)
    assert any(run["decision"] == "queued" and run["ended_at"] for run in runs)


def test_learn_failure_sets_cooldown_ends_log_and_releases_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed run is logged as failed, enters cooldown, then becomes retryable."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        learner,
        "time",
        types.SimpleNamespace(monotonic=lambda: clock["now"]),
    )
    monkeypatch.setattr(config, "COOLDOWN_MINUTES", 10)

    classify_calls: list[str] = []

    def fake_classify(question: Any, history: Any = None) -> dict[str, Any]:
        classify_calls.append(question)
        return _ok_classification()

    monkeypatch.setattr(scope_classifier, "classify", fake_classify)
    monkeypatch.setattr(
        research, "research", lambda query: [dict(item) for item in SOURCES]
    )
    monkeypatch.setattr(
        synthesizer, "synthesize", lambda query, sources: dict(DRAFT)
    )

    validate_calls = {"count": 0}

    def flaky_validate(entry: dict[str, Any], sources: list[dict[str, str]]) -> dict[str, Any]:
        validate_calls["count"] += 1
        if validate_calls["count"] == 1:
            raise RuntimeError("temporary judge outage")
        return _validation("pending", score=0.7)

    monkeypatch.setattr(validator, "validate", flaky_validate)

    # First attempt fails inside the validator step.
    first = learner.learn(QUESTION, bot_reply=FALLBACK)
    assert first["decision"] == "failed"
    assert "validator" in first["reason"]
    assert "RuntimeError" in first["reason"]

    key = learner._normalize_question(QUESTION)
    with learner._GUARD_LOCK:
        assert key not in learner._IN_FLIGHT
        assert key in learner._FAILED_AT

    first_runs = pipeline_log.get_log()
    assert len(first_runs) == 1
    assert first_runs[0]["decision"] == "failed"
    assert first_runs[0]["ended_at"]

    # A retry one second later is blocked by the 10-minute cooldown.
    clock["now"] = 1001.0
    second = learner.learn(QUESTION, bot_reply=FALLBACK)
    assert second["decision"] == "ignored_cooldown"
    assert "failed recently" in second["reason"]
    assert "600" in second["reason"] or "599" in second["reason"]
    assert len(classify_calls) == 1

    # After the cooldown expires (600 seconds), a retry can run and succeed.
    clock["now"] = 1001.0 + 601.0
    third = learner.learn(QUESTION, bot_reply=FALLBACK)
    assert third["decision"] == "queued"
    assert len(classify_calls) == 2
    with learner._GUARD_LOCK:
        assert key not in learner._FAILED_AT
        assert key not in learner._IN_FLIGHT


def test_learn_failed_bot_call_still_ends_run_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When learner asks the bot itself and the call fails, the log still closes."""
    def failing_tax_answer(question: str) -> str:
        raise RuntimeError("simulated bot failure")

    monkeypatch.setattr(tax_bot, "answer", failing_tax_answer)
    monkeypatch.setattr(scope_classifier, "classify", _fail_if_called)

    result = learner.learn(QUESTION)

    assert result["decision"] == "failed"
    assert "gap_detector" in result["reason"]
    assert "RuntimeError" in result["reason"]
    run = pipeline_log.get_log()[-1]
    assert run["decision"] == "failed"
    assert run["ended_at"]
    assert kb_store.load_kb() == []
    assert kb_store.list_pending() == []
    key = learner._normalize_question(QUESTION)
    with learner._GUARD_LOCK:
        assert key not in learner._IN_FLIGHT
