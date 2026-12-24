# Focused tests for the remaining pending-queue and pending-threshold gaps.
# All external Gemini/Tavily calls are mocked; storage paths come from the
# autouse isolate_part_b_data fixture in tests/conftest.py.

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from backend import (
    config,
    kb_store,
    learner,
    research,
    scope_classifier,
    synthesizer,
    tax_bot,
    validator,
)
from backend.main import app

FALLBACK = config.FALLBACK_MESSAGE
QUESTION = "What is the TDS rate on rent under Section 194-IB?"
CLEAN_QUESTION = "What is the TDS rate on rent under Section 194-IB?"
SOURCE_URL = "https://www.incometaxindia.gov.in/w/tds-on-rent"
SECOND_SOURCE_URL = "https://www.incometaxindia.gov.in/w/tds-on-rent-details"
SOURCE_TEXT = (
    "Section 194-IB provides that an individual or HUF shall deduct tax from "
    "rent for land or building at the rate of 2% if the rent paid or payable "
    "exceeds Rs. 50,000 per month or part of the month."
)
LEARNED_FACT = (
    "Under Section 194-IB, an individual or HUF must deduct TDS at 2% on rent "
    "above Rs. 50,000 per month."
)
LEARNED_MARKER = "2% on rent above Rs. 50,000"
SOURCES: list[dict[str, str]] = [
    {"url": SOURCE_URL, "title": "TDS on Rent", "text": SOURCE_TEXT}
]
DRAFT: dict[str, Any] = {
    "answerable": True,
    "topic": "TDS on rent under Section 194-IB",
    "content": LEARNED_FACT,
    "applies_to": "not stated",
    "sources_used": [SOURCE_URL],
}

_MISSING = object()


@pytest.fixture
def client() -> TestClient:
    """Return a FastAPI test client for the isolated app."""
    return TestClient(app)


def _pending_payload(**overrides: Any) -> dict[str, Any]:
    """Return one valid pending-queue payload, with optional overrides."""
    payload: dict[str, Any] = {
        "question": "What is TDS on rent under Section 194-I?",
        "topic": "TDS on rent under Section 194-I",
        "content": "TDS on rent is 10% for land or building.",
        "applies_to": "FY 2026-27",
        "sources": [SOURCE_URL],
        "score": 0.72,
        "validator_notes": "Needs human confirmation.",
    }
    payload.update(overrides)
    return payload


def _install_fake_external_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    *,
    judge_score: float,
    judge_notes: str = "All claims are supported by the official source.",
    unsupported_claims: list[str] | None = None,
) -> dict[str, Any]:
    """Fake only Gemini/Tavily boundaries while keeping internal steps real."""
    calls: dict[str, Any] = {
        "bot": 0,
        "classifier": 0,
        "tavily": 0,
        "synth": 0,
        "judge": 0,
    }

    def fake_bot_ask(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["bot"] += 1
        if LEARNED_MARKER in system:
            return LEARNED_FACT
        return FALLBACK

    monkeypatch.setattr(tax_bot, "ask_llm", fake_bot_ask)

    classification: dict[str, Any] = {
        "is_tax": True,
        "kb_useful": True,
        "reason": "general",
        "confidence": 0.95,
        "clean_question": CLEAN_QUESTION,
    }

    def fake_classifier_ask(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["classifier"] += 1
        return json.dumps(classification)

    monkeypatch.setattr(scope_classifier, "ask_llm", fake_classifier_ask)
    monkeypatch.setattr(config, "TAVILY_API_KEY", "unit-test-tavily-key")

    class FakeTavilyClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def search(self, **kwargs: Any) -> dict[str, Any]:
            calls["tavily"] += 1
            return {
                "results": [
                    {
                        "url": SOURCE_URL,
                        "title": "TDS on Rent by Certain Individual or HUF",
                        "content": SOURCE_TEXT,
                    }
                ]
            }

    monkeypatch.setattr(research, "TavilyClient", FakeTavilyClient)

    def fake_synth_ask(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["synth"] += 1
        return json.dumps(DRAFT)

    monkeypatch.setattr(synthesizer, "ask_llm", fake_synth_ask)

    claims = list(unsupported_claims or [])

    def fake_judge_ask(
        system: str,
        prompt: str,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        calls["judge"] += 1
        return json.dumps(
            {
                "score": judge_score,
                "unsupported_claims": claims,
                "notes": judge_notes,
            }
        )

    monkeypatch.setattr(validator, "ask_llm", fake_judge_ask)
    return calls


def _install_mocked_validator_pipeline(
    monkeypatch: pytest.MonkeyPatch, validation: dict[str, Any]
) -> None:
    """Patch steps before the validator and return a fixed validation result."""
    monkeypatch.setattr(
        scope_classifier,
        "classify",
        lambda question, history=None: {
            "is_tax": True,
            "kb_useful": True,
            "reason": "general",
            "confidence": 0.94,
            "clean_question": CLEAN_QUESTION,
        },
    )
    monkeypatch.setattr(
        research, "research", lambda query: [dict(item) for item in SOURCES]
    )
    monkeypatch.setattr(
        synthesizer, "synthesize", lambda question, sources: dict(DRAFT)
    )
    monkeypatch.setattr(
        validator, "validate", lambda entry, sources: dict(validation)
    )


# ---------------------------------------------------------------------------
# 1. Exact score boundaries through learner.learn() and the real validator
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("judge_score", "expected_decision"),
    [
        (0.599, "rejected"),
        (0.60, "queued"),
        (0.849, "queued"),
        (0.85, "added"),
    ],
)
def test_learn_real_validator_score_boundaries_route_correctly(
    monkeypatch: pytest.MonkeyPatch,
    judge_score: float,
    expected_decision: str,
) -> None:
    """Real validator thresholds route exact boundary scores without live APIs."""
    calls = _install_fake_external_boundaries(
        monkeypatch, judge_score=judge_score
    )

    result = learner.learn(QUESTION, bot_reply=FALLBACK)
    kb_entries = kb_store.load_kb()
    pending_items = kb_store.list_pending()

    assert result["decision"] == expected_decision
    assert result["resolved"] is (expected_decision == "added")
    # Only auto_add re-asks the bot; rejected/pending paths stop earlier.
    assert calls["bot"] == (1 if expected_decision == "added" else 0)

    if expected_decision == "rejected":
        assert result["new_answer"] is None
        assert kb_entries == []
        assert pending_items == []
    elif expected_decision == "queued":
        assert result["new_answer"] is None
        assert kb_entries == []
        assert len(pending_items) == 1
        saved = pending_items[0]
        assert saved["id"] == "pend_001"
        assert saved["status"] == "pending"
        assert saved["question"] == CLEAN_QUESTION
        assert saved["topic"] == DRAFT["topic"]
        assert saved["content"] == DRAFT["content"]
        assert saved["sources"] == [SOURCE_URL]
        assert saved["score"] == pytest.approx(judge_score)
        assert saved["validator_notes"]
    else:
        assert result["new_answer"] == LEARNED_FACT
        assert pending_items == []
        assert len(kb_entries) == 1
        saved = kb_entries[0]
        assert saved["id"] == "kb_001"
        assert saved["topic"] == DRAFT["topic"]
        assert saved["content"] == DRAFT["content"]
        assert saved["sources"] == [SOURCE_URL]
        assert saved["score"] == pytest.approx(judge_score)
        assert saved["added_by"] == "auto"
        assert saved["applies_to"] == "not stated"


# ---------------------------------------------------------------------------
# 2. Threshold overrides through learner.learn() and POST /chat-auto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["learner", "chat_auto"])
@pytest.mark.parametrize(
    ("judge_score", "auto_threshold", "pending_threshold", "expected_decision"),
    [
        # Default config would auto-add 0.92, but a higher AUTO threshold queues it.
        (0.92, 0.95, 0.90, "queued"),
        # Default config would queue 0.78, but a higher PENDING threshold rejects it.
        (0.78, 0.90, 0.80, "rejected"),
        # Default config would queue 0.70, but a lower AUTO threshold auto-adds it.
        (0.70, 0.70, 0.60, "added"),
    ],
)
def test_threshold_overrides_flow_through_learner_and_chat_auto(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    judge_score: float,
    auto_threshold: float,
    pending_threshold: float,
    expected_decision: str,
) -> None:
    """Changing config thresholds at call time changes learner and API routing."""
    monkeypatch.setattr(config, "AUTO_ADD_THRESHOLD", auto_threshold)
    monkeypatch.setattr(config, "PENDING_THRESHOLD", pending_threshold)
    _install_fake_external_boundaries(monkeypatch, judge_score=judge_score)

    if route == "learner":
        result = learner.learn(QUESTION, bot_reply=FALLBACK)
        decision = result["decision"]
        new_answer = result["new_answer"]
    else:
        response = client.post("/chat-auto", json={"question": QUESTION})
        assert response.status_code == 200
        body = response.json()
        assert body["answer"] == FALLBACK
        assert body["learning"]["triggered"] is True
        decision = body["learning"]["decision"]
        new_answer = body["learning"]["new_answer"]

    assert decision == expected_decision
    assert len(kb_store.load_kb()) == (1 if expected_decision == "added" else 0)
    assert len(kb_store.list_pending()) == (
        1 if expected_decision == "queued" else 0
    )
    if expected_decision == "added":
        assert new_answer == LEARNED_FACT
        assert kb_store.load_kb()[0]["score"] == pytest.approx(judge_score)
    else:
        assert new_answer is None


# ---------------------------------------------------------------------------
# 3. Pending routing with empty or missing validator notes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "validation",
    [
        {
            "decision": "pending",
            "score": 0.72,
            "notes": "",
            "unsupported_claims": [],
        },
        {
            "decision": "pending",
            "score": 0.72,
            "unsupported_claims": [],
        },
    ],
    ids=["empty_notes", "missing_notes"],
)
def test_learn_pending_forwards_empty_or_missing_validator_notes_cleanly(
    monkeypatch: pytest.MonkeyPatch, validation: dict[str, Any]
) -> None:
    """Empty/missing notes queue safely and produce no trailing reason text."""
    _install_mocked_validator_pipeline(monkeypatch, validation)

    result = learner.learn(QUESTION, bot_reply=FALLBACK)

    assert result == {
        "decision": "queued",
        "reason": "Queued for human review (validator score 0.72).",
        "new_answer": None,
        "resolved": False,
    }
    pending = kb_store.list_pending()
    assert len(pending) == 1
    assert pending[0]["validator_notes"] == ""
    assert pending[0]["question"] == CLEAN_QUESTION
    assert pending[0]["status"] == "pending"
    assert kb_store.load_kb() == []


# ---------------------------------------------------------------------------
# 4. add_pending() malformed-payload handling without queue mutation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("topic", _MISSING),
        ("topic", "   "),
        ("topic", 123),
        ("content", _MISSING),
        ("content", ""),
        ("content", 456),
        ("sources", _MISSING),
        ("sources", []),
        ("sources", "not-a-list"),
        ("sources", [SOURCE_URL, "   "]),
        ("sources", [123]),
        ("question", None),
        ("question", 789),
        ("question", ["What is TDS?"]),
        ("score", _MISSING),
        ("score", -0.01),
        ("score", 1.01),
        ("score", True),
        ("score", "0.72"),
        ("score", float("nan")),
        ("score", float("inf")),
    ],
)
def test_add_pending_rejects_malformed_payloads_without_mutating_queue(
    isolate_part_b_data: dict[str, Path],
    field: str,
    bad_value: Any,
) -> None:
    """Malformed required fields raise and leave pending.json byte-identical."""
    seed = kb_store.add_pending(
        _pending_payload(
            question="Seed pending question?",
            topic="Seed pending topic",
            content="Seed pending content.",
        )
    )
    pending_path = isolate_part_b_data["pending"]
    before_bytes = pending_path.read_bytes()
    before_items = kb_store.list_pending()

    bad_payload = _pending_payload()
    if bad_value is _MISSING:
        bad_payload.pop(field, None)
    else:
        bad_payload[field] = bad_value

    with pytest.raises(ValueError):
        kb_store.add_pending(bad_payload)

    assert pending_path.read_bytes() == before_bytes
    assert kb_store.list_pending() == before_items == [seed]


@pytest.mark.parametrize("question_field", [_MISSING, "", "   "])
def test_add_pending_currently_normalizes_missing_or_blank_question(
    question_field: Any,
) -> None:
    """Document current behavior: missing/blank question becomes an empty string."""
    payload = _pending_payload()
    if question_field is _MISSING:
        payload.pop("question", None)
    else:
        payload["question"] = question_field

    saved = kb_store.add_pending(payload)

    assert saved["question"] == ""
    assert saved["id"] == "pend_001"
    assert saved["status"] == "pending"


def test_add_pending_ignores_supplied_ids_and_generates_unique_ids() -> None:
    """Blank or duplicate caller ids are ignored in favor of unique server ids."""
    first = kb_store.add_pending(_pending_payload(id="   "))
    second = kb_store.add_pending(_pending_payload(id=first["id"]))
    third = kb_store.add_pending(_pending_payload(id="pend_002"))

    ids = [item["id"] for item in kb_store.list_pending()]
    assert ids == ["pend_001", "pend_002", "pend_003"]
    assert first["id"] == "pend_001"
    assert second["id"] == "pend_002"
    assert third["id"] == "pend_003"
    assert len(set(ids)) == len(ids)
    assert all(entry_id.strip() for entry_id in ids)


# ---------------------------------------------------------------------------
# 5. Unsupported claims with high score reject through learner and API
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["learner", "chat_auto"])
def test_unsupported_claims_high_score_rejected_and_never_queued(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """A high judge score cannot overcome unsupported claims in the full flow."""
    calls = _install_fake_external_boundaries(
        monkeypatch,
        judge_score=0.99,
        judge_notes="One generated claim is not supported by the source.",
        unsupported_claims=["Rent threshold is Rs. 100,000 per month."],
    )

    add_pending_calls: list[dict[str, Any]] = []
    original_add_pending = kb_store.add_pending

    def spy_add_pending(payload: dict[str, Any]) -> dict[str, Any]:
        add_pending_calls.append(dict(payload))
        return original_add_pending(payload)

    monkeypatch.setattr(kb_store, "add_pending", spy_add_pending)

    if route == "learner":
        result = learner.learn(QUESTION, bot_reply=FALLBACK)
        assert result["decision"] == "rejected"
        assert result["new_answer"] is None
        assert result["resolved"] is False
        assert "Unsupported claim" in result["reason"]
    else:
        response = client.post("/chat-auto", json={"question": QUESTION})
        assert response.status_code == 200
        body = response.json()
        assert body["answer"] == FALLBACK
        assert body["learning"]["triggered"] is True
        assert body["learning"]["decision"] == "rejected"
        assert body["learning"]["new_answer"] is None
        assert "Unsupported claim" in body["learning"]["reason"]

    assert add_pending_calls == []
    assert kb_store.list_pending() == []
    assert kb_store.load_kb() == []
    # Empty KB makes the initial /chat-auto bot call skip the LLM, and no
    # rejected run reaches an auto-add re-ask.
    assert calls["bot"] == 0


# ---------------------------------------------------------------------------
# 6. add_pending() sources_used fallback behavior
# ---------------------------------------------------------------------------


def test_add_pending_falls_back_to_populated_sources_used_when_sources_absent() -> None:
    """The synthesizer's sources_used key works when sources is absent."""
    payload = _pending_payload(sources_used=[SOURCE_URL])
    payload.pop("sources")

    saved = kb_store.add_pending(payload)

    assert saved["sources"] == [SOURCE_URL]
    assert kb_store.list_pending() == [saved]


def test_add_pending_falls_back_to_sources_used_when_sources_is_empty() -> None:
    """An empty sources list falls back to a populated sources_used list."""
    saved = kb_store.add_pending(
        _pending_payload(sources=[], sources_used=[SOURCE_URL])
    )

    assert saved["sources"] == [SOURCE_URL]


def test_add_pending_prefers_non_empty_sources_over_sources_used() -> None:
    """Populated sources wins over a different sources_used value."""
    saved = kb_store.add_pending(
        _pending_payload(
            sources=[SOURCE_URL], sources_used=[SECOND_SOURCE_URL]
        )
    )

    assert saved["sources"] == [SOURCE_URL]


@pytest.mark.parametrize(
    "changes",
    [
        {"sources": []},
        {"sources": [], "sources_used": []},
        {"sources": None, "sources_used": None},
    ],
    ids=["both_absent", "both_empty", "both_none"],
)
def test_add_pending_absent_or_empty_sources_used_rejects_without_mutation(
    isolate_part_b_data: dict[str, Path], changes: dict[str, Any]
) -> None:
    """If neither sources nor sources_used is populated, nothing is written."""
    payload = _pending_payload()
    payload.pop("sources")
    payload.update(changes)
    pending_path = isolate_part_b_data["pending"]

    with pytest.raises(ValueError):
        kb_store.add_pending(payload)

    assert not pending_path.exists()
    assert kb_store.list_pending() == []


# ---------------------------------------------------------------------------
# 7. Multi-item approve/reject only mutates the target item
# ---------------------------------------------------------------------------


def test_multi_item_approve_and_reject_mutate_only_target_siblings(
    isolate_part_b_data: dict[str, Path],
) -> None:
    """Sibling pending rows remain exactly unchanged after approve and reject."""
    first = kb_store.add_pending(
        _pending_payload(
            question="First pending question?",
            topic="First pending topic",
            content="First pending content.",
            score=0.65,
        )
    )
    second = kb_store.add_pending(
        _pending_payload(
            question="Second pending question?",
            topic="Second pending topic",
            content="Second pending content.",
            score=0.72,
        )
    )
    third = kb_store.add_pending(
        _pending_payload(
            question="Third pending question?",
            topic="Third pending topic",
            content="Third pending content.",
            score=0.78,
        )
    )

    approved = kb_store.approve_pending(second["id"])
    after_approve = kb_store.list_pending()
    assert after_approve == [
        first,
        {**second, "status": "approved"},
        third,
    ]
    assert kb_store.load_kb() == [approved]

    rejected = kb_store.reject_pending(third["id"], "Needs an official citation.")
    after_reject = kb_store.list_pending()
    assert after_reject == [
        first,
        {**second, "status": "approved"},
        {
            **third,
            "status": "rejected",
            "rejection_reason": "Needs an official citation.",
        },
    ]
    assert rejected["status"] == "rejected"
    assert kb_store.load_kb() == [approved]
    assert json.loads(isolate_part_b_data["pending"].read_text(encoding="utf-8")) == after_reject


# ---------------------------------------------------------------------------
# 8. Approval metadata does not copy pending-only/internal fields to kb.json
# ---------------------------------------------------------------------------


def test_approve_pending_strips_score_and_internal_fields_from_kb_entry() -> None:
    """Approved KB entries keep KB metadata and omit score and pending-only fields."""
    pending = kb_store.add_pending(
        _pending_payload(
            question="What is TDS on rent under Section 194-I?",
            topic="TDS on rent under Section 194-I",
            content="TDS on rent is 10% for land or building.",
            applies_to="FY 2026-27",
            score=0.72,
            validator_notes="Needs a human to confirm the rate.",
        )
    )

    approved = kb_store.approve_pending(pending["id"])

    assert approved == kb_store.load_kb()[0]
    assert approved["id"] == "kb_001"
    assert approved["topic"] == pending["topic"]
    assert approved["content"] == pending["content"]
    assert approved["sources"] == [SOURCE_URL]
    assert approved["applies_to"] == "FY 2026-27"
    assert approved["added_by"] == "human"
    assert approved["added_at"]
    assert set(approved) == {
        "id",
        "topic",
        "content",
        "sources",
        "applies_to",
        "added_at",
        "added_by",
    }
    for pending_only_field in (
        "question",
        "score",
        "validator_notes",
        "status",
        "created_at",
        "rejection_reason",
    ):
        assert pending_only_field not in approved
