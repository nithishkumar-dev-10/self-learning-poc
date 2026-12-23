# Additional offline API, error-shape, and security tests for backend/main.py.
# All storage is isolated under tmp_path by conftest.py; AI and storage
# functions are mocked where a route's error path is being checked.

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from backend import config, kb_store, learner, main as main_module, pipeline_log, tax_bot
from backend.main import app

FALLBACK = config.FALLBACK_MESSAGE
SECRET = "unit-test-secret-value-12345"
SOURCE_URL = "https://www.incometaxindia.gov.in/w/tds-rent"


@pytest.fixture
def client() -> TestClient:
    """Return a test client for the FastAPI app."""
    return TestClient(app)


def _kb_payload(**overrides: Any) -> dict[str, Any]:
    """Return a valid POST /kb body."""
    payload: dict[str, Any] = {
        "topic": "TDS on rent",
        "content": "TDS on rent is 10% under Section 194-I.",
        "sources": [SOURCE_URL],
        "added_by": "human",
    }
    payload.update(overrides)
    return payload


def _pending_payload(**overrides: Any) -> dict[str, Any]:
    """Return a valid pending queue payload."""
    payload: dict[str, Any] = {
        "question": "What is TDS on rent?",
        "topic": "TDS on rent under Section 194-I",
        "content": "TDS on rent is 10% for land or building.",
        "applies_to": "FY 2026-27",
        "sources": [SOURCE_URL],
        "score": 0.72,
        "validator_notes": "Needs human confirmation.",
    }
    payload.update(overrides)
    return payload


def _raise_secret(*args: Any, **kwargs: Any) -> Any:
    """Raise an error whose text contains a secret value."""
    raise RuntimeError(f"simulated failure with secret={SECRET}")


# ---------------------------------------------------------------------------
# /chat
# ---------------------------------------------------------------------------


def test_chat_clean_500_when_bot_raises_without_secret_leak(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A bot exception becomes a friendly 500 and never leaks its message."""
    monkeypatch.setattr(tax_bot, "answer", _raise_secret)

    response = client.post("/chat", json={"question": "What is PAN?"})

    assert response.status_code == 500
    assert "could not process your request" in response.json()["detail"]
    body_text = response.text
    assert SECRET not in body_text
    assert "RuntimeError" not in body_text
    assert "Traceback" not in body_text
    logged = capsys.readouterr().out
    assert SECRET not in logged
    assert "Error in POST /chat (RuntimeError)" in logged


@pytest.mark.parametrize("bad_question", [123, None, ["What is PAN?"], {"a": 1}])
def test_chat_wrong_question_type_returns_422(
    client: TestClient, bad_question: Any
) -> None:
    """Non-string question values fail Pydantic validation with HTTP 422."""
    response = client.post("/chat", json={"question": bad_question})

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# /kb
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "expected_status", "detail_part"),
    [
        ({"topic": "   "}, 400, "topic"),
        ({"content": "   "}, 400, "content"),
        ({"sources": [""]}, 400, "sources"),
        ({"sources": ["   "]}, 400, "sources"),
        ({"sources": []}, 400, "sources"),
        ({"added_by": "robot"}, 400, "added_by"),
        ({"added_by": "   "}, 400, "added_by"),
        ({"topic": 123}, 422, None),
        ({"content": None}, 422, None),
        ({"sources": "https://example.test"}, 422, None),
        ({"missing_topic": True}, 422, None),
    ],
)
def test_post_kb_rejects_invalid_payloads_and_writes_nothing(
    client: TestClient,
    overrides: dict[str, Any],
    expected_status: int,
    detail_part: str | None,
) -> None:
    """Blank fields, invalid added_by, and wrong field types are rejected."""
    payload = _kb_payload(**overrides)
    if overrides.get("missing_topic"):
        payload.pop("topic", None)

    response = client.post("/kb", json=payload)

    assert response.status_code == expected_status
    if detail_part is not None:
        assert detail_part in response.json()["detail"]
    assert client.get("/kb").json() == []


def test_get_kb_corrupt_file_returns_clean_500(client: TestClient) -> None:
    """A corrupt kb.json returns a clean 500 without touching the file."""
    kb_path = Path(config.KB_PATH)
    kb_path.write_text("{broken kb", encoding="utf-8")

    response = client.get("/kb")

    assert response.status_code == 500
    assert "Could not load the knowledge base" in response.json()["detail"]
    assert kb_path.read_text(encoding="utf-8") == "{broken kb"


def test_post_kb_corrupt_existing_kb_returns_clean_500(client: TestClient) -> None:
    """A corrupt existing KB fails POST /kb cleanly instead of overwriting it."""
    kb_path = Path(config.KB_PATH)
    kb_path.write_text("{broken kb", encoding="utf-8")

    response = client.post("/kb", json=_kb_payload())

    assert response.status_code == 500
    assert "Could not load the knowledge base" in response.json()["detail"]
    assert kb_path.read_text(encoding="utf-8") == "{broken kb"


def test_post_kb_ignores_spoofed_id_and_added_at(client: TestClient) -> None:
    """Server-generated id and added_at are not overridable by request extras."""
    payload = _kb_payload(id="kb_999", added_at="1999-01-01T00:00:00+00:00")

    response = client.post("/kb", json=payload)

    assert response.status_code == 201
    created = response.json()
    assert created["id"] == "kb_001"
    assert created["added_at"] != "1999-01-01T00:00:00+00:00"


def test_post_kb_generates_next_id_after_a_gap(client: TestClient) -> None:
    """ID generation picks one above the highest existing kb_NNN id."""
    entries = [
        {
            "id": entry_id,
            "topic": f"Existing {entry_id}",
            "content": f"Existing content for {entry_id}.",
            "sources": [SOURCE_URL],
            "added_at": "2026-01-01T00:00:00+00:00",
            "added_by": "seed",
        }
        for entry_id in ("kb_001", "kb_009")
    ]
    kb_store.save_kb(entries)

    response = client.post("/kb", json=_kb_payload())

    assert response.status_code == 201
    assert response.json()["id"] == "kb_010"
    assert [entry["id"] for entry in client.get("/kb").json()] == [
        "kb_001",
        "kb_009",
        "kb_010",
    ]


def test_post_kb_rejects_duplicate_topic_and_leaves_kb_unchanged(
    client: TestClient,
) -> None:
    """POST /kb rejects a duplicate topic with 400 and keeps the KB unchanged."""
    first = client.post("/kb", json=_kb_payload())
    assert first.status_code == 201
    before = client.get("/kb").json()

    duplicate = client.post(
        "/kb",
        json=_kb_payload(
            topic="  tds ON rent!!! ",
            content="A different explanation for the same topic.",
        ),
    )

    assert duplicate.status_code == 400
    assert "duplicate" in duplicate.json()["detail"].lower()
    assert client.get("/kb").json() == before


def test_post_kb_rejects_duplicate_content_after_normalization(
    client: TestClient,
) -> None:
    """POST /kb rejects duplicate normalized content even with a new topic."""
    assert client.post("/kb", json=_kb_payload()).status_code == 201
    before = client.get("/kb").json()

    duplicate = client.post(
        "/kb",
        json=_kb_payload(
            topic="A new topic label",
            content="  TDS ON RENT is 10% under Section 194-I!!! ",
        ),
    )

    assert duplicate.status_code == 400
    assert "duplicate" in duplicate.json()["detail"].lower()
    assert client.get("/kb").json() == before


def test_post_kb_allows_distinct_topic_and_content(
    client: TestClient,
) -> None:
    """Distinct topic and content are accepted as a second KB entry."""
    assert client.post("/kb", json=_kb_payload()).status_code == 201

    second = client.post(
        "/kb",
        json=_kb_payload(
            topic="TDS on professional fees",
            content="Section 194J applies to fees for professional services.",
        ),
    )

    assert second.status_code == 201
    assert [entry["id"] for entry in client.get("/kb").json()] == [
        "kb_001",
        "kb_002",
    ]


# ---------------------------------------------------------------------------
# /chat-auto, /learn, /log
# ---------------------------------------------------------------------------


def test_chat_auto_non_dict_learner_summary_returns_clean_500(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A non-dictionary learner result is a clean 500, not a crash page."""
    monkeypatch.setattr(tax_bot, "answer", lambda question: FALLBACK)
    monkeypatch.setattr(learner, "learn", lambda *a, **k: ["not", "a", "dict"])

    response = client.post("/chat-auto", json={"question": "What is PAN?"})

    assert response.status_code == 500
    assert "learning step could not finish" in response.json()["detail"]
    assert "Traceback" not in response.text
    assert "list" not in response.json()["detail"].lower()
    capsys.readouterr()


def test_chat_auto_returns_triggered_summary_for_failed_learning(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fallback reply with a failed learner summary returns 200 and details."""
    summary = {
        "decision": "failed",
        "reason": "Learning failed during research: RuntimeError: boom",
        "new_answer": None,
        "resolved": False,
    }
    seen: dict[str, Any] = {}

    def fake_learn(question: str, bot_reply: Any = None, history: Any = None) -> dict:
        seen.update(
            {"question": question, "bot_reply": bot_reply, "history": history}
        )
        return summary

    monkeypatch.setattr(tax_bot, "answer", lambda question: FALLBACK)
    monkeypatch.setattr(learner, "learn", fake_learn)
    history = [{"role": "user", "content": "Earlier tax chat"}]

    response = client.post(
        "/chat-auto",
        json={"question": "  What is PAN?  ", "history": history},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == FALLBACK
    assert body["learning"] == {
        "triggered": True,
        "decision": "failed",
        "reason": summary["reason"],
        "new_answer": None,
    }
    assert seen == {
        "question": "What is PAN?",
        "bot_reply": FALLBACK,
        "history": history,
    }


def test_learn_endpoint_handles_failed_learner_summary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /learn returns the learner's failed summary cleanly with HTTP 200."""
    monkeypatch.setattr(
        learner,
        "learn",
        lambda question, history=None: {
            "decision": "failed",
            "reason": "Could not start a pipeline run",
            "new_answer": None,
            "resolved": False,
        },
    )

    response = client.post("/learn", json={"question": "What is PAN?"})

    assert response.status_code == 200
    assert response.json() == {
        "decision": "failed",
        "reason": "Could not start a pipeline run",
        "new_answer": None,
        "resolved": False,
    }


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/chat-auto", {"question": 123}),
        ("/chat-auto", {"question": "What is PAN?", "history": "not-a-list"}),
        ("/chat-auto", {"question": "What is PAN?", "history": ["not-a-dict"]}),
        ("/learn", {"question": None}),
        ("/learn", {"question": "What is PAN?", "history": 12}),
        ("/learn", {"question": "What is PAN?", "history": [123]}),
    ],
)
def test_learning_routes_validate_request_types(
    client: TestClient, path: str, body: dict[str, Any]
) -> None:
    """Wrong-type question/history values fail Pydantic validation with 422."""
    response = client.post(path, json=body)

    assert response.status_code == 422


def test_get_log_missing_file_returns_empty_and_corrupt_shapes_500(
    client: TestClient,
) -> None:
    """GET /log treats a missing log as [], but rejects corrupt log shapes."""
    assert client.get("/log").status_code == 200
    assert client.get("/log").json() == []

    log_path = Path(config.LOG_PATH)
    log_path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    response = client.get("/log")
    assert response.status_code == 500
    assert "Could not load the pipeline log" in response.json()["detail"]
    assert log_path.read_text(encoding="utf-8") == json.dumps({"not": "a list"})

    log_path.write_text("{broken log", encoding="utf-8")
    response = client.get("/log")
    assert response.status_code == 500
    assert "Could not load the pipeline log" in response.json()["detail"]
    assert log_path.read_text(encoding="utf-8") == "{broken log"


# ---------------------------------------------------------------------------
# /pending, approve, reject
# ---------------------------------------------------------------------------


def test_get_pending_corrupt_shapes_returns_clean_500(client: TestClient) -> None:
    """A corrupt or non-list pending queue returns a clean 500."""
    pending_path = Path(config.PENDING_PATH)
    for payload in ("{broken pending", json.dumps({"not": "a list"})):
        pending_path.write_text(payload, encoding="utf-8")

        response = client.get("/pending")

        assert response.status_code == 500
        assert "Could not load the pending review queue" in response.json()["detail"]
        assert pending_path.read_text(encoding="utf-8") == payload


def test_reject_corrupt_pending_queue_returns_clean_500(
    client: TestClient,
) -> None:
    """Rejecting against a corrupt queue fails cleanly and leaves it unchanged."""
    pending_path = Path(config.PENDING_PATH)
    pending_path.write_text("{broken pending", encoding="utf-8")

    response = client.post(
        "/pending/pend_001/reject", json={"reason": "Invalid entry"}
    )

    assert response.status_code == 500
    assert "Could not read the knowledge base or pending queue" in response.json()["detail"]
    assert pending_path.read_text(encoding="utf-8") == "{broken pending"


@pytest.mark.parametrize("bad_reason", [123, ["not", "a", "string"], {"x": 1}])
def test_reject_wrong_reason_type_returns_422_and_keeps_pending(
    client: TestClient, bad_reason: Any
) -> None:
    """A non-string rejection reason fails validation without changing state."""
    pending = kb_store.add_pending(_pending_payload())

    response = client.post(
        f"/pending/{pending['id']}/reject", json={"reason": bad_reason}
    )

    assert response.status_code == 422
    stored = client.get("/pending").json()
    assert len(stored) == 1
    assert stored[0]["status"] == "pending"
    assert "rejection_reason" not in stored[0]


def test_reject_then_approve_returns_409_and_keeps_audit_fields(
    client: TestClient,
) -> None:
    """A rejected item cannot later be approved and keeps its full audit record."""
    pending = kb_store.add_pending(_pending_payload())
    reason = "Needs an official source check."

    reject_response = client.post(
        f"/pending/{pending['id']}/reject", json={"reason": reason}
    )
    assert reject_response.status_code == 200
    rejected = reject_response.json()
    assert rejected == {
        **pending,
        "status": "rejected",
        "rejection_reason": reason,
    }

    approve_response = client.post(f"/pending/{pending['id']}/approve")
    assert approve_response.status_code == 409
    assert "status is 'rejected'" in approve_response.json()["detail"]

    assert client.get("/kb").json() == []
    stored = client.get("/pending").json()
    assert stored == [rejected]


def test_approve_then_reject_returns_409_and_keeps_kb_entry(
    client: TestClient,
) -> None:
    """An approved item cannot later be rejected."""
    pending = kb_store.add_pending(_pending_payload())

    approve_response = client.post(f"/pending/{pending['id']}/approve")
    assert approve_response.status_code == 200
    entry = approve_response.json()
    assert entry["added_by"] == "human"

    reject_response = client.post(
        f"/pending/{pending['id']}/reject", json={"reason": "Too late"}
    )
    assert reject_response.status_code == 409
    assert "status is 'approved'" in reject_response.json()["detail"]

    assert client.get("/kb").json() == [entry]
    stored = client.get("/pending").json()
    assert stored[0]["status"] == "approved"
    assert "rejection_reason" not in stored[0]


def test_approve_pending_duplicates_existing_kb_topic_returns_409(
    client: TestClient,
) -> None:
    """Approval refuses to create a duplicate KB topic and leaves both files intact."""
    kb_entry = {
        "id": "kb_001",
        "topic": "TDS on rent under Section 194-I",
        "content": "Different existing content for rent TDS.",
        "sources": [SOURCE_URL],
        "added_at": "2026-01-01T00:00:00+00:00",
        "added_by": "seed",
    }
    kb_store.save_kb([kb_entry])
    pending = kb_store.add_pending(
        _pending_payload(topic="  TDS on rent under Section 194-I!  ")
    )
    pending_path = Path(config.PENDING_PATH)
    pending_text = pending_path.read_text(encoding="utf-8")

    response = client.post(f"/pending/{pending['id']}/approve")

    assert response.status_code == 409
    assert "Duplicate topic already exists" in response.json()["detail"]
    assert client.get("/kb").json() == [kb_entry]
    assert pending_path.read_text(encoding="utf-8") == pending_text


# ---------------------------------------------------------------------------
# Secret redaction across routes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "target_module", "target_attr", "body"),
    [
        ("post", "/chat", "tax_bot", "answer", {"question": "What is PAN?"}),
        ("post", "/chat-auto", "tax_bot", "answer", {"question": "What is PAN?"}),
        ("post", "/learn", "learner", "learn", {"question": "What is PAN?"}),
        ("get", "/kb", "kb_store", "load_kb", None),
        (
            "post",
            "/kb",
            "kb_store",
            "add_entry",
            _kb_payload(),
        ),
        ("get", "/log", "pipeline_log", "get_log", None),
        ("get", "/pending", "kb_store", "list_pending", None),
        (
            "post",
            "/pending/pend_001/approve",
            "kb_store",
            "approve_pending",
            None,
        ),
        (
            "post",
            "/pending/pend_001/reject",
            "kb_store",
            "reject_pending",
            json.dumps({"reason": "bad"}),
        ),
    ],
)
def test_500_responses_and_logs_do_not_leak_exception_secrets(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    method: str,
    path: str,
    target_module: str,
    target_attr: str,
    body: Any,
) -> None:
    """Route exception handlers return friendly details and redact exception text."""
    module_map = {
        "tax_bot": tax_bot,
        "learner": learner,
        "kb_store": kb_store,
        "pipeline_log": pipeline_log,
    }
    target = module_map[target_module]
    monkeypatch.setattr(target, target_attr, _raise_secret)
    if body is not None and isinstance(body, str):
        response = client.request(method, path, content=body, headers={"Content-Type": "application/json"})
    elif body is not None:
        response = client.request(method, path, json=body)
    else:
        response = client.request(method, path)

    assert response.status_code == 500
    assert response.json()["detail"]
    assert SECRET not in response.text
    assert "RuntimeError" not in response.text
    assert "Traceback" not in response.text
    logged = capsys.readouterr().out
    assert SECRET not in logged
    if "pending/pend_001" not in path:
        assert "RuntimeError" in logged


def test_post_kb_generic_exception_returns_clean_500(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unexpected save error on POST /kb is a friendly 500 with no secret."""
    monkeypatch.setattr(kb_store, "add_entry", _raise_secret)

    response = client.post("/kb", json=_kb_payload())

    assert response.status_code == 500
    assert "Could not save the knowledge base entry" in response.json()["detail"]
    assert SECRET not in response.text
    logged = capsys.readouterr().out
    assert SECRET not in logged
    assert "Error in POST /kb (RuntimeError)" in logged


def test_unknown_route_returns_404(client: TestClient) -> None:
    """Unknown routes return FastAPI's normal 404, not an unhandled crash."""
    response = client.get("/does-not-exist")

    assert response.status_code == 404


def test_root_returns_clean_404_before_frontend_is_built(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """GET / fails cleanly with 404 when frontend/dist/index.html is not built yet."""
    monkeypatch.setattr(main_module, "FRONTEND_DIST_DIR", tmp_path)

    response = client.get("/")

    assert response.status_code == 404
    assert "Frontend is not available yet" in response.json()["detail"]
    assert "Traceback" not in response.text


def test_root_serves_built_frontend_index_when_present(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """GET / serves frontend/dist/index.html as HTML for same-origin Step 10 UI."""
    index_path = tmp_path / "index.html"
    index_path.write_text("<h1>Tax demo</h1>", encoding="utf-8")
    monkeypatch.setattr(main_module, "FRONTEND_DIST_DIR", tmp_path)

    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == "<h1>Tax demo</h1>"


def test_root_serves_index_after_npm_build(client: TestClient) -> None:
    """GET / serves the real Vite build as 200 text/html once frontend is built."""
    built_index = main_module.FRONTEND_DIST_DIR / "index.html"
    if not built_index.is_file():
        pytest.skip("Run `npm run build` inside frontend/ to create the build.")

    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<div id="root"></div>' in response.text
