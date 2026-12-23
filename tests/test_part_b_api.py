# Offline API tests for Part A endpoints and Part B routes in backend/main.py.
# All storage is isolated under tmp_path by conftest.py; AI modules are mocked.

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from backend import config, kb_store, learner, pipeline_log, tax_bot
from backend.main import app

FALLBACK = config.FALLBACK_MESSAGE
SOURCE_URL = "https://www.incometax.gov.in/w/tds-rent"


@pytest.fixture
def client() -> TestClient:
    """Return a test client for the FastAPI app."""
    return TestClient(app)


def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
    """Raise if a step that should not run is called."""
    raise AssertionError("This mocked function must not be called in this test")


def _pending_payload(
    question: str = "What is TDS on rent?",
    topic: str = "TDS on rent under Section 194-I",
    content: str = "TDS on rent is 10% for land or building.",
) -> dict[str, Any]:
    """Return a valid pending item payload for queue/API tests."""
    return {
        "question": question,
        "topic": topic,
        "content": content,
        "applies_to": "FY 2026-27",
        "sources": [SOURCE_URL],
        "score": 0.72,
        "validator_notes": "Needs a human to confirm the wording.",
    }


def test_part_a_health_chat_and_kb_endpoints_are_preserved(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The original health, /chat and GET/POST /kb endpoints still work."""
    assert client.get("/health").json() == {"status": "ok"}

    asked: list[str] = []

    def fake_answer(question: str) -> str:
        asked.append(question)
        return f"Covered answer for: {question}"

    monkeypatch.setattr(tax_bot, "answer", fake_answer)

    chat_response = client.post("/chat", json={"question": "  What is TDS on rent?  "})
    assert chat_response.status_code == 200
    assert chat_response.json() == {
        "answer": "Covered answer for: What is TDS on rent?"
    }
    assert asked == ["What is TDS on rent?"]

    blank_chat = client.post("/chat", json={"question": "   "})
    assert blank_chat.status_code == 400
    assert "cannot be empty" in blank_chat.json()["detail"]

    missing_question = client.post("/chat", json={})
    assert missing_question.status_code == 422

    # GET /kb reads the isolated temporary KB.
    assert client.get("/kb").json() == []

    create_response = client.post(
        "/kb",
        json={
            "topic": "TDS on rent",
            "content": "TDS on rent is 10% under Section 194-I.",
            "sources": [SOURCE_URL],
            "added_by": "human",
        },
    )
    assert create_response.status_code == 201
    created = create_response.json()
    assert created["id"] == "kb_001"
    assert created["topic"] == "TDS on rent"
    assert created["added_by"] == "human"
    assert created["added_at"]
    assert client.get("/kb").json() == [created]

    bad_create = client.post(
        "/kb",
        json={
            "topic": "TDS on rent",
            "content": "Duplicate topic.",
            "sources": [],
            "added_by": "human",
        },
    )
    assert bad_create.status_code == 400
    assert "sources" in bad_create.json()["detail"]


def test_chat_auto_with_covered_answer_does_not_trigger_learning(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-fallback bot reply returns learning.triggered=False and skips learn()."""
    asked: list[str] = []

    def fake_answer(question: str) -> str:
        asked.append(question)
        return "TDS on rent is 10% for land or building."

    monkeypatch.setattr(tax_bot, "answer", fake_answer)
    monkeypatch.setattr(learner, "learn", _fail_if_called)

    response = client.post("/chat-auto", json={"question": "  What is TDS on rent?  "})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "TDS on rent is 10% for land or building."
    assert body["learning"]["triggered"] is False
    assert body["learning"]["decision"] is None
    assert body["learning"]["new_answer"] is None
    assert "not the fallback message" in body["learning"]["reason"]
    assert asked == ["What is TDS on rent?"]


def test_chat_auto_with_fallback_runs_learner_with_history(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fallback reply synchronously calls learner.learn() and returns its summary."""
    history = [
        {"role": "user", "content": "Please explain TDS."},
        {"role": "assistant", "content": "Which payment are you asking about?"},
    ]
    seen: dict[str, Any] = {}

    def fake_answer(question: str) -> str:
        seen["answer_question"] = question
        return FALLBACK

    def fake_learn(
        question: str,
        bot_reply: str | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        seen["learn_args"] = {
            "question": question,
            "bot_reply": bot_reply,
            "history": history,
        }
        return {
            "decision": "added",
            "reason": "Added to the knowledge base (validator score 0.93).",
            "new_answer": "TDS on rent is 10%.",
            "resolved": True,
        }

    monkeypatch.setattr(tax_bot, "answer", fake_answer)
    monkeypatch.setattr(learner, "learn", fake_learn)

    response = client.post(
        "/chat-auto",
        json={"question": "  What is TDS on rent?  ", "history": history},
    )

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "answer": FALLBACK,
        "learning": {
            "triggered": True,
            "decision": "added",
            "reason": "Added to the knowledge base (validator score 0.93).",
            "new_answer": "TDS on rent is 10%.",
        },
    }
    assert seen["answer_question"] == "What is TDS on rent?"
    assert seen["learn_args"] == {
        "question": "What is TDS on rent?",
        "bot_reply": FALLBACK,
        "history": history,
    }


def test_chat_auto_returns_clean_500_when_bot_or_learner_raises(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unexpected errors become clean 500 JSON without raw exception text."""
    def failing_answer(question: str) -> str:
        raise RuntimeError("secret backend outage details")

    monkeypatch.setattr(tax_bot, "answer", failing_answer)

    bot_error = client.post("/chat-auto", json={"question": "What is TDS on rent?"})
    assert bot_error.status_code == 500
    assert "could not process your request" in bot_error.json()["detail"]
    assert "secret backend outage details" not in bot_error.text

    monkeypatch.setattr(tax_bot, "answer", lambda question: FALLBACK)

    def failing_learn(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("secret learner stack trace")

    monkeypatch.setattr(learner, "learn", failing_learn)

    learner_error = client.post("/chat-auto", json={"question": "What is TDS on rent?"})
    assert learner_error.status_code == 500
    assert "learning step could not finish" in learner_error.json()["detail"]
    assert "secret learner stack trace" not in learner_error.text


def test_learn_endpoint_returns_summary_and_passes_history(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /learn runs the learner and returns decision/reason/new_answer/resolved."""
    seen: dict[str, Any] = {}
    history = [{"role": "user", "content": "Follow-up context"}]

    def fake_learn(
        question: str,
        bot_reply: str | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        seen.update(
            {
                "question": question,
                "bot_reply": bot_reply,
                "history": history,
            }
        )
        return {
            "decision": "queued",
            "reason": "Queued for human review (validator score 0.72).",
            "new_answer": None,
            "resolved": False,
        }

    monkeypatch.setattr(learner, "learn", fake_learn)

    response = client.post(
        "/learn",
        json={"question": "  What is TDS on rent?  ", "history": history},
    )

    assert response.status_code == 200
    assert response.json() == {
        "decision": "queued",
        "reason": "Queued for human review (validator score 0.72).",
        "new_answer": None,
        "resolved": False,
    }
    assert seen == {
        "question": "What is TDS on rent?",
        "bot_reply": None,
        "history": history,
    }


def test_learn_and_chat_auto_validate_blank_and_missing_questions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blank questions return 400; missing or wrong-typed fields return 422."""
    monkeypatch.setattr(learner, "learn", _fail_if_called)
    monkeypatch.setattr(tax_bot, "answer", _fail_if_called)

    for path in ("/learn", "/chat-auto"):
        blank = client.post(path, json={"question": "  \t "})
        assert blank.status_code == 400
        assert "cannot be empty" in blank.json()["detail"]

        missing = client.post(path, json={})
        assert missing.status_code == 422

        wrong_history = client.post(
            path, json={"question": "What is TDS on rent?", "history": "not-a-list"}
        )
        assert wrong_history.status_code == 422


def test_learn_returns_clean_500_on_learner_exception_or_bad_shape(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /learn catches unexpected exceptions and non-dict learner results."""
    def failing_learn(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("secret pipeline failure")

    monkeypatch.setattr(learner, "learn", failing_learn)
    error_response = client.post("/learn", json={"question": "What is TDS on rent?"})
    assert error_response.status_code == 500
    assert "learning pipeline" in error_response.json()["detail"]
    assert "secret pipeline failure" not in error_response.text

    monkeypatch.setattr(learner, "learn", lambda *args, **kwargs: None)
    bad_shape = client.post("/learn", json={"question": "What is TDS on rent?"})
    assert bad_shape.status_code == 500
    assert "learning pipeline" in bad_shape.json()["detail"]


def test_log_endpoint_reads_runs_and_reports_corrupt_log_cleanly(
    client: TestClient, isolate_part_b_data: dict[str, Path]
) -> None:
    """GET /log returns run records and a clean 500 if data/learn_log.json is broken."""
    run_id = pipeline_log.start_run("What is TDS on rent?")
    pipeline_log.log_step(run_id, "gap_detector", "ok", "gap=true")
    pipeline_log.end_run(run_id, "no_sources", "Research found nothing.")

    response = client.get("/log")
    assert response.status_code == 200
    runs = response.json()
    assert len(runs) == 1
    assert runs[0]["run_id"] == run_id
    assert runs[0]["decision"] == "no_sources"
    assert runs[0]["ended_at"]
    assert runs[0]["steps"][0]["name"] == "gap_detector"

    isolate_part_b_data["log"].write_text("{broken json", encoding="utf-8")
    corrupt = client.get("/log")
    assert corrupt.status_code == 500
    assert "data/learn_log.json" in corrupt.json()["detail"]
    assert "JSONDecodeError" not in corrupt.text


def test_pending_endpoint_lists_items_and_reports_corrupt_queue_cleanly(
    client: TestClient, isolate_part_b_data: dict[str, Path]
) -> None:
    """GET /pending returns the queue and a clean 500 when its JSON is broken."""
    assert client.get("/pending").json() == []

    first = kb_store.add_pending(_pending_payload())
    second = kb_store.add_pending(
        _pending_payload(
            question="What is the tax rate?",
            topic="Tax rate topic",
            content="This is a pending content sample.",
        )
    )

    response = client.get("/pending")
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [first["id"], second["id"]]

    isolate_part_b_data["pending"].write_text("{not json", encoding="utf-8")
    corrupt = client.get("/pending")
    assert corrupt.status_code == 500
    assert "data/pending.json" in corrupt.json()["detail"]
    assert "JSONDecodeError" not in corrupt.text


def test_approve_pending_route_promotes_once_and_maps_error_statuses(
    client: TestClient, isolate_part_b_data: dict[str, Path]
) -> None:
    """Approve succeeds once, then gives 409; missing id gives 404."""
    pending = kb_store.add_pending(_pending_payload())

    response = client.post(f"/pending/{pending['id']}/approve")
    assert response.status_code == 200
    approved = response.json()
    assert approved["id"] == "kb_001"
    assert approved["added_by"] == "human"
    assert approved["topic"] == pending["topic"]
    assert approved["content"] == pending["content"]
    assert kb_store.load_kb() == [approved]

    # Second approval -> 409 conflict, no duplicate KB entry.
    again = client.post(f"/pending/{pending['id']}/approve")
    assert again.status_code == 409
    assert "status is 'approved'" in again.json()["detail"]
    assert len(kb_store.load_kb()) == 1

    # Unknown id -> 404 not found.
    missing = client.post("/pending/pend_missing/approve")
    assert missing.status_code == 404
    assert "was not found" in missing.json()["detail"]

    # Whitespace-only id -> 400 validation error from kb_store.
    blank_id = client.post("/pending/%20/approve")
    assert blank_id.status_code == 400
    assert "non-empty string" in blank_id.json()["detail"]

    # Broken KB file -> clean 500 and the pending item is not changed.
    # Use a still-pending item because approval loads the KB for duplicate checks.
    pending_two = kb_store.add_pending(
        _pending_payload(
            question="Second pending question?",
            topic="Second pending review topic",
            content="Second pending content sample.",
        )
    )
    isolate_part_b_data["kb"].write_text("{broken", encoding="utf-8")
    corrupt_kb = client.post(f"/pending/{pending_two['id']}/approve")
    assert corrupt_kb.status_code == 500
    assert "Could not read the knowledge base or pending queue" in corrupt_kb.json()["detail"]
    assert "JSONDecodeError" not in corrupt_kb.text
    pending_two_after = next(
        item for item in kb_store.list_pending() if item["id"] == pending_two["id"]
    )
    assert pending_two_after["status"] == "pending"


def test_reject_pending_route_records_reason_keeps_item_and_maps_errors(
    client: TestClient,
) -> None:
    """Reject keeps the item for audit, supports an optional reason, and maps 404/409/400."""
    pending_one = kb_store.add_pending(_pending_payload())

    rejected = client.post(
        f"/pending/{pending_one['id']}/reject",
        json={"reason": "Rate differs for this assessment year."},
    )
    assert rejected.status_code == 200
    body = rejected.json()
    assert body["id"] == pending_one["id"]
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == "Rate differs for this assessment year."
    assert kb_store.load_kb() == []
    assert kb_store.list_pending()[0]["status"] == "rejected"

    # Already rejected -> 409 conflict.
    again = client.post(f"/pending/{pending_one['id']}/reject")
    assert again.status_code == 409
    assert "status is 'rejected'" in again.json()["detail"]

    # Reject with no body works and leaves out rejection_reason.
    pending_two = kb_store.add_pending(
        _pending_payload(
            question="Another pending question?",
            topic="Another pending topic",
            content="Another pending content sample.",
        )
    )
    no_body = client.post(f"/pending/{pending_two['id']}/reject")
    assert no_body.status_code == 200
    assert no_body.json()["status"] == "rejected"
    assert "rejection_reason" not in no_body.json()

    missing = client.post("/pending/pend_missing/reject")
    assert missing.status_code == 404
    assert "was not found" in missing.json()["detail"]

    blank_id = client.post("/pending/%20/reject")
    assert blank_id.status_code == 400
    assert "non-empty string" in blank_id.json()["detail"]
