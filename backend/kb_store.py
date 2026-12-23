# Reads and writes the knowledge base (data/kb.json) and the human review
# queue (data/pending.json).
#
# Part A contract kept intact: load_kb(), save_kb(entries), add_entry(entry).
#
# Part B Step 7 additions:
#   add_auto_entry(entry, score, applies_to="not stated")
#   add_pending(entry)
#   list_pending()
#   approve_pending(pending_id)
#   reject_pending(pending_id, reason="")
#
# Safety rules:
#   - Every write uses a temp file + os.replace so files are never half-written.
#   - Separate thread locks serialize kb.json and pending.json updates.
#   - Rejected pending items stay in pending.json for audit; they are never deleted.
#   - Approving requires status "pending", so an item cannot be approved twice.

import json
import math
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import KB_PATH, PENDING_PATH

# Allowed values for the added_by field per project data contract.
ALLOWED_ADDED_BY: tuple[str, ...] = ("seed", "auto", "human")

# Fields every knowledge base entry must have before it can be saved.
REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "topic",
    "content",
    "sources",
    "added_at",
    "added_by",
)

# Serializes KB read-modify-write so concurrent requests cannot lose entries.
_WRITE_LOCK = threading.Lock()

# Serializes pending queue read-modify-write separately from KB writes.
_PENDING_LOCK = threading.Lock()


class KBLoadError(ValueError):
    """Raised when data/kb.json exists but cannot be parsed into a valid list of entries."""


class PendingLoadError(ValueError):
    """Raised when data/pending.json exists but cannot be parsed into a list of entries."""


def _now_iso() -> str:
    """Return the current UTC time in ISO format for added_at/created_at."""
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, data: Any, temp_prefix: str) -> None:
    """Safely write any JSON value with temp file + flush/fsync + atomic replace."""
    path.parent.mkdir(parents=True, exist_ok=True)

    # Temp file in the same folder keeps os.replace() atomic on one filesystem.
    fd, tmp_name = tempfile.mkstemp(
        prefix=temp_prefix,
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(data, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.write("\n")
            # Flush Python's buffer and ask the OS to push bytes to disk first.
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        os.replace(tmp_path, path)
    except Exception:
        # Clean up the leftover temp file if writing or replacing failed.
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def load_kb() -> list[dict[str, Any]]:
    """Read and return all KB entries fresh from disk on every call."""
    # Never cache in memory: when Part B or a human updates kb.json, the bot
    # must see the new facts on the very next request without restarting.
    kb_path = Path(KB_PATH)
    if not kb_path.exists():
        # A missing file on first run is safe to treat as an empty knowledge base.
        return []

    try:
        raw_text = kb_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise KBLoadError(
            f"Knowledge base file '{kb_path}' contains invalid JSON at line "
            f"{exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Could not read knowledge base file '{kb_path}': {exc}"
        ) from exc

    if not isinstance(data, list):
        raise KBLoadError(
            f"Knowledge base file '{kb_path}' must contain a JSON list of entries."
        )

    # Every entry must be a JSON object so callers can safely use .get() on it.
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise KBLoadError(
                f"Knowledge base file '{kb_path}' entry at index {index} must be a JSON object."
            )

    return data


def save_kb(entries: list[dict[str, Any]]) -> None:
    """Safely write all KB entries to disk using a temporary file and atomic replace."""
    _atomic_write_json(Path(KB_PATH), entries, ".kb_")


def _load_pending_unlocked() -> list[dict[str, Any]]:
    """Read data/pending.json fresh. Caller must hold _PENDING_LOCK."""
    pending_path = Path(PENDING_PATH)
    if not pending_path.exists():
        # No review queue file yet means an empty queue, not an error.
        return []

    try:
        raw_text = pending_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise PendingLoadError(
            f"Pending queue file '{pending_path}' contains invalid JSON at line "
            f"{exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Could not read pending queue file '{pending_path}': {exc}"
        ) from exc

    if not isinstance(data, list):
        raise PendingLoadError(
            f"Pending queue file '{pending_path}' must contain a JSON list of entries."
        )

    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise PendingLoadError(
                f"Pending queue file '{pending_path}' entry at index {index} must be a JSON object."
            )

    return data


def _save_pending_unlocked(entries: list[dict[str, Any]]) -> None:
    """Safely write pending entries. Caller must hold _PENDING_LOCK."""
    _atomic_write_json(Path(PENDING_PATH), entries, ".pending_")


def _next_entry_id(entries: list[dict[str, Any]], prefix: str) -> str:
    """Generate the next sequential id such as kb_013 or pend_001."""
    existing_ids = {str(entry.get("id", "")) for entry in entries}
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    highest = 0
    for entry_id in existing_ids:
        match = pattern.match(entry_id)
        if match:
            highest = max(highest, int(match.group(1)))

    next_num = highest + 1
    candidate = f"{prefix}{next_num:03d}"
    while candidate in existing_ids:
        next_num += 1
        candidate = f"{prefix}{next_num:03d}"
    return candidate


def _normalize_for_duplicates(value: Any) -> str:
    """Normalize topic/content so case and punctuation do not hide duplicates."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _find_duplicate(
    entries: list[dict[str, Any]], topic: str, content: str
) -> str | None:
    """Return a clear duplicate message if topic/content already exists, else None."""
    normalized_topic = _normalize_for_duplicates(topic)
    normalized_content = _normalize_for_duplicates(content)

    for existing in entries:
        if not isinstance(existing, dict):
            continue
        existing_topic = _normalize_for_duplicates(existing.get("topic"))
        existing_content = _normalize_for_duplicates(existing.get("content"))
        if normalized_topic and normalized_topic == existing_topic:
            return (
                "Duplicate topic already exists in the knowledge base: "
                f"'{existing.get('topic', '')}'."
            )
        if normalized_content and normalized_content == existing_content:
            return (
                "Duplicate content already exists in the knowledge base "
                f"(topic: '{existing.get('topic', '')}')."
            )
    return None


def _clean_required_text(value: Any, field_name: str) -> str:
    """Return a stripped non-empty string or raise a human-friendly ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Field '{field_name}' must be a non-empty string.")
    return value.strip()


def _clean_url_list(value: Any, field_name: str) -> list[str]:
    """Return a non-empty list of clean URL strings, or raise a clear error."""
    if not isinstance(value, list) or not value:
        raise ValueError(
            f"Field '{field_name}' must be a non-empty list of URL strings."
        )

    cleaned: list[str] = []
    for url in value:
        if not isinstance(url, str) or not url.strip():
            raise ValueError(
                f"Field '{field_name}' must contain only non-empty URL strings."
            )
        clean_url = url.strip()
        if clean_url not in cleaned:
            cleaned.append(clean_url)
    return cleaned


def _clean_score(value: Any, field_name: str = "score") -> float:
    """Validate a confidence/validator score as a finite number from 0 to 1."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Field '{field_name}' must be a number from 0 to 1.")
    score = float(value)
    if not math.isfinite(score) or not (0.0 <= score <= 1.0):
        raise ValueError(f"Field '{field_name}' must be between 0 and 1.")
    return score


def _entry_sources(entry: dict[str, Any]) -> Any:
    """Accept sources from either 'sources' or the synthesizer's 'sources_used'."""
    raw_sources = entry.get("sources")
    if not raw_sources:
        raw_sources = entry.get("sources_used")
    return raw_sources


def _validate_entry(entry: dict[str, Any]) -> None:
    """Check that a KB entry has all required fields in the expected shape."""
    if not isinstance(entry, dict):
        raise ValueError("KB entry must be a JSON object (dictionary).")

    missing = [field for field in REQUIRED_FIELDS if field not in entry]
    if missing:
        raise ValueError(f"KB entry is missing required field(s): {', '.join(missing)}")

    for field in ("id", "topic", "content", "added_at", "added_by"):
        value = entry[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"KB entry field '{field}' must be a non-empty string.")

    sources = entry["sources"]
    if not isinstance(sources, list) or not sources or not all(
        isinstance(url, str) and url.strip() for url in sources
    ):
        raise ValueError(
            "KB entry field 'sources' must be a non-empty list of URL strings."
        )

    if entry["added_by"] not in ALLOWED_ADDED_BY:
        raise ValueError(
            "KB entry field 'added_by' must be one of: seed, auto, human."
        )


def add_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Validate a new KB entry, reject duplicate IDs, save it, and return it."""
    _validate_entry(entry)

    # Hold the lock around the full read-modify-write so two concurrent adds
    # cannot both read the old list and overwrite each other.
    with _WRITE_LOCK:
        # Re-read from disk so duplicate checking sees the latest saved entries.
        entries = load_kb()
        duplicate_message = _find_duplicate(entries, entry["topic"], entry["content"])
        if duplicate_message:
            raise ValueError(duplicate_message)

        existing_ids = {item.get("id") for item in entries}
        if entry["id"] in existing_ids:
            raise ValueError(
                f"Duplicate KB entry id '{entry['id']}'. Every entry must have a unique id."
            )

        saved_entry = dict(entry)
        entries.append(saved_entry)
        save_kb(entries)
        return saved_entry


def add_auto_entry(
    entry: dict, score: float, applies_to: str = "not stated"
) -> dict[str, Any]:
    """Add an auto-approved entry to kb.json with added_by='auto'.

    Stores the validator score, applies_to, sources, a unique id and added_at.
    Rejects duplicate topic/content so the same fact is not added twice.
    """
    if not isinstance(entry, dict):
        raise ValueError("Auto entry must be a JSON object (dictionary).")

    topic = _clean_required_text(entry.get("topic"), "topic")
    content = _clean_required_text(entry.get("content"), "content")
    sources = _clean_url_list(_entry_sources(entry), "sources")
    clean_score = _clean_score(score, "score")
    clean_applies_to = (
        applies_to.strip()
        if isinstance(applies_to, str) and applies_to.strip()
        else "not stated"
    )

    # Hold the KB lock around duplicate check + id generation + save.
    with _WRITE_LOCK:
        entries = load_kb()
        duplicate_message = _find_duplicate(entries, topic, content)
        if duplicate_message:
            raise ValueError(duplicate_message)

        saved_entry: dict[str, Any] = {
            "id": _next_entry_id(entries, "kb_"),
            "topic": topic,
            "content": content,
            "sources": sources,
            "applies_to": clean_applies_to,
            "score": clean_score,
            "added_at": _now_iso(),
            "added_by": "auto",
        }
        entries.append(saved_entry)
        save_kb(entries)
        return saved_entry


def add_pending(entry: dict) -> dict[str, Any]:
    """Append a pending review item to data/pending.json and return it."""
    if not isinstance(entry, dict):
        raise ValueError("Pending entry must be a JSON object (dictionary).")

    question_raw = entry.get("question", "")
    if not isinstance(question_raw, str):
        raise ValueError("Field 'question' must be a string.")
    topic = _clean_required_text(entry.get("topic"), "topic")
    content = _clean_required_text(entry.get("content"), "content")
    sources = _clean_url_list(_entry_sources(entry), "sources")
    clean_score = _clean_score(entry.get("score"), "score")

    applies_to_raw = entry.get("applies_to")
    applies_to = (
        applies_to_raw.strip()
        if isinstance(applies_to_raw, str) and applies_to_raw.strip()
        else "not stated"
    )

    notes_raw = entry.get("validator_notes")
    if notes_raw is None:
        notes_raw = entry.get("notes", "")
    validator_notes = notes_raw.strip() if isinstance(notes_raw, str) else ""

    # Lock the pending queue for the whole read-modify-write.
    with _PENDING_LOCK:
        pending_entries = _load_pending_unlocked()
        saved_item: dict[str, Any] = {
            "id": _next_entry_id(pending_entries, "pend_"),
            "question": question_raw.strip(),
            "topic": topic,
            "content": content,
            "applies_to": applies_to,
            "sources": sources,
            "score": clean_score,
            "validator_notes": validator_notes,
            "status": "pending",
            "created_at": _now_iso(),
        }
        pending_entries.append(saved_item)
        _save_pending_unlocked(pending_entries)
        return saved_item


def list_pending() -> list[dict[str, Any]]:
    """Read data/pending.json fresh and return all queue items ([] if missing)."""
    with _PENDING_LOCK:
        return _load_pending_unlocked()


def approve_pending(pending_id: str) -> dict[str, Any]:
    """Promote a pending item into kb.json with added_by='human'.

    The pending item is kept in pending.json with status='approved' so it
    cannot be approved a second time. Returns the new KB entry.
    """
    if not isinstance(pending_id, str) or not pending_id.strip():
        raise ValueError("Pending entry id must be a non-empty string.")
    clean_id = pending_id.strip()

    # Lock order is always KB lock then pending lock to avoid deadlocks.
    with _WRITE_LOCK:
        with _PENDING_LOCK:
            pending_entries = _load_pending_unlocked()
            target_index: int | None = None
            for index, item in enumerate(pending_entries):
                if str(item.get("id", "")) == clean_id:
                    target_index = index
                    break
            if target_index is None:
                raise ValueError(f"Pending entry '{clean_id}' was not found.")

            target = pending_entries[target_index]
            current_status = target.get("status")
            if current_status != "pending":
                raise ValueError(
                    f"Pending entry '{clean_id}' cannot be approved because its "
                    f"status is '{current_status}'."
                )

            topic = _clean_required_text(target.get("topic"), "topic")
            content = _clean_required_text(target.get("content"), "content")
            sources = _clean_url_list(target.get("sources"), "sources")
            applies_to_raw = target.get("applies_to")
            applies_to = (
                applies_to_raw.strip()
                if isinstance(applies_to_raw, str) and applies_to_raw.strip()
                else "not stated"
            )

            kb_entries = load_kb()
            duplicate_message = _find_duplicate(kb_entries, topic, content)
            if duplicate_message:
                raise ValueError(
                    f"Cannot approve pending entry '{clean_id}': {duplicate_message}"
                )

            new_kb_entry: dict[str, Any] = {
                "id": _next_entry_id(kb_entries, "kb_"),
                "topic": topic,
                "content": content,
                "sources": sources,
                "applies_to": applies_to,
                "added_at": _now_iso(),
                "added_by": "human",
            }
            previous_kb_entries = list(kb_entries)
            kb_entries.append(new_kb_entry)
            save_kb(kb_entries)

            # Mark the pending item approved only after the KB write succeeds.
            updated_pending = [dict(item) for item in pending_entries]
            updated_pending[target_index] = {**target, "status": "approved"}
            try:
                _save_pending_unlocked(updated_pending)
            except Exception as pending_exc:
                # Roll back the KB write if saving the queue status failed.
                rollback_error: Exception | None = None
                try:
                    save_kb(previous_kb_entries)
                except Exception as exc:
                    rollback_error = exc

                rollback_verified = rollback_error is None
                if rollback_verified:
                    try:
                        current_kb = load_kb()
                    except Exception as exc:
                        rollback_error = exc
                        rollback_verified = False
                    else:
                        if any(
                            str(item.get("id", "")) == new_kb_entry["id"]
                            for item in current_kb
                        ):
                            rollback_verified = False

                if not rollback_verified:
                    raise RuntimeError(
                        "Could not approve the pending entry safely: saving the pending "
                        "status failed and the knowledge base rollback could not be "
                        "confirmed. Check the knowledge base and pending queue before "
                        "trying again."
                    ) from pending_exc
                raise

            return new_kb_entry


def reject_pending(pending_id: str, reason: str = "") -> dict[str, Any]:
    """Mark a pending item rejected but keep it in pending.json for audit."""
    if not isinstance(pending_id, str) or not pending_id.strip():
        raise ValueError("Pending entry id must be a non-empty string.")
    clean_id = pending_id.strip()

    with _PENDING_LOCK:
        pending_entries = _load_pending_unlocked()
        target_index: int | None = None
        for index, item in enumerate(pending_entries):
            if str(item.get("id", "")) == clean_id:
                target_index = index
                break
        if target_index is None:
            raise ValueError(f"Pending entry '{clean_id}' was not found.")

        target = pending_entries[target_index]
        current_status = target.get("status")
        if current_status != "pending":
            raise ValueError(
                f"Pending entry '{clean_id}' cannot be rejected because its "
                f"status is '{current_status}'."
            )

        updated_item = {**target, "status": "rejected"}
        clean_reason = reason.strip() if isinstance(reason, str) else ""
        if clean_reason:
            updated_item["rejection_reason"] = clean_reason

        # Replace in place; never remove the rejected item.
        pending_entries[target_index] = updated_item
        _save_pending_unlocked(pending_entries)
        return updated_item


if __name__ == "__main__":
    # Test runner for Step 7. It snapshots the real KB and pending queue first,
    # runs against fake records, then restores everything in a finally block.
    failures = 0

    original_kb = load_kb()
    pending_path = Path(PENDING_PATH)
    pending_existed = pending_path.exists()
    original_pending = list_pending() if pending_existed else []

    fake_kb_ids: list[str] = []
    fake_pending_ids: list[str] = []
    cleanup_ok = True

    try:
        # 1. Auto-added entry stores auto metadata and rejects duplicates.
        auto_source = "https://www.incometax.gov.in/test-auto-step7"
        auto_entry = add_auto_entry(
            {
                "topic": "Step 7 auto-add smoke test",
                "content": "This is a fake test entry for auto-add cleanup only.",
                "sources": [auto_source],
            },
            score=0.91,
            applies_to="FY 2099-00",
        )
        fake_kb_ids.append(auto_entry["id"])
        auto_ok = (
            auto_entry["added_by"] == "auto"
            and auto_entry["score"] == 0.91
            and auto_entry["applies_to"] == "FY 2099-00"
            and auto_entry["sources"] == [auto_source]
            and bool(auto_entry["added_at"])
            and any(item.get("id") == auto_entry["id"] for item in load_kb())
        )
        failures += 0 if auto_ok else 1
        print(f"[{'PASS' if auto_ok else 'FAIL'}] add_auto_entry -> {auto_entry}")

        duplicate_rejected = False
        try:
            add_auto_entry(
                {
                    "topic": "Step 7 auto-add duplicate smoke test",
                    "content": "This is a fake test entry for auto-add cleanup only.",
                    "sources": [auto_source],
                },
                score=0.9,
            )
        except ValueError as exc:
            duplicate_rejected = "Duplicate" in str(exc)
        failures += 0 if duplicate_rejected else 1
        print(
            f"[{'PASS' if duplicate_rejected else 'FAIL'}] Duplicate auto entry "
            "rejected"
        )

        # 2. Add a pending entry and verify it is stored with status pending.
        pending_one = add_pending(
            {
                "question": "What is the fake test rule for approval?",
                "topic": "Step 7 pending approval smoke test",
                "content": "This is a fake pending test entry for approval cleanup only.",
                "applies_to": "FY 2099-00",
                "sources": ["https://www.incometax.gov.in/test-pending-approve"],
                "score": 0.75,
                "validator_notes": "Fake pending entry for the approval test.",
            }
        )
        fake_pending_ids.append(pending_one["id"])
        pending_add_ok = (
            pending_one["status"] == "pending"
            and pending_one["question"] == "What is the fake test rule for approval?"
            and bool(pending_one["created_at"])
            and any(
                item.get("id") == pending_one["id"] for item in list_pending()
            )
        )
        failures += 0 if pending_add_ok else 1
        print(
            f"[{'PASS' if pending_add_ok else 'FAIL'}] add_pending -> "
            f"{pending_one}"
        )

        # 3. Approve it: it should appear in kb.json with added_by="human",
        #    and a second approval must fail.
        moved_entry = approve_pending(pending_one["id"])
        fake_kb_ids.append(moved_entry["id"])
        moved_in_kb = next(
            (
                item
                for item in load_kb()
                if item.get("id") == moved_entry["id"]
            ),
            None,
        )
        pending_after_approve = next(
            (
                item
                for item in list_pending()
                if item.get("id") == pending_one["id"]
            ),
            None,
        )
        approve_twice_rejected = False
        try:
            approve_pending(pending_one["id"])
        except ValueError:
            approve_twice_rejected = True

        approve_ok = (
            moved_entry.get("added_by") == "human"
            and moved_in_kb is not None
            and moved_in_kb.get("added_by") == "human"
            and pending_after_approve is not None
            and pending_after_approve.get("status") == "approved"
            and approve_twice_rejected
        )
        failures += 0 if approve_ok else 1
        print(
            f"[{'PASS' if approve_ok else 'FAIL'}] approve_pending promoted entry "
            f"with added_by='human' and blocked second approval\n    {moved_entry}"
        )

        # 4. Reject a second pending entry: it must stay in list_pending()
        #    with status rejected, and cannot be approved later.
        pending_two = add_pending(
            {
                "question": "What is the fake test rule for rejection?",
                "topic": "Step 7 pending rejection smoke test",
                "content": "This is a fake pending test entry for rejection cleanup only.",
                "applies_to": "not stated",
                "sources": ["https://www.incometax.gov.in/test-pending-reject"],
                "score": 0.65,
                "validator_notes": "Fake pending entry for the rejection test.",
            }
        )
        fake_pending_ids.append(pending_two["id"])
        rejected_item = reject_pending(
            pending_two["id"], "Fake rejection reason for audit test."
        )
        pending_after_reject = next(
            (
                item
                for item in list_pending()
                if item.get("id") == pending_two["id"]
            ),
            None,
        )
        reapprove_rejected = False
        try:
            approve_pending(pending_two["id"])
        except ValueError:
            reapprove_rejected = True

        reject_ok = (
            rejected_item.get("status") == "rejected"
            and pending_after_reject is not None
            and pending_after_reject.get("status") == "rejected"
            and pending_after_reject.get("rejection_reason")
            == "Fake rejection reason for audit test."
            and reapprove_rejected
        )
        failures += 0 if reject_ok else 1
        print(
            f"[{'PASS' if reject_ok else 'FAIL'}] reject_pending kept item in "
            f"pending queue and blocked approval\n    {rejected_item}"
        )

        # Local error test (no file changes): approving a missing id fails clearly.
        missing_rejected = False
        try:
            approve_pending("pend_does_not_exist")
        except ValueError as exc:
            missing_rejected = "not found" in str(exc).lower()
        failures += 0 if missing_rejected else 1
        print(
            f"[{'PASS' if missing_rejected else 'FAIL'}] Approving missing pending "
            "id returns a clear ValueError"
        )
    finally:
        # Restore the exact pre-test KB list and pending queue so only fake
        # records are removed. If pending.json did not exist before the test,
        # remove the test-created file.
        try:
            save_kb(original_kb)
            with _PENDING_LOCK:
                if pending_existed:
                    _save_pending_unlocked(original_pending)
                elif pending_path.exists():
                    pending_path.unlink()

            remaining_kb_ids = {
                item.get("id") for item in load_kb() if isinstance(item, dict)
            }
            remaining_pending_ids = {
                item.get("id") for item in list_pending() if isinstance(item, dict)
            }
            cleanup_ok = all(
                fake_id not in remaining_kb_ids for fake_id in fake_kb_ids
            ) and all(
                fake_id not in remaining_pending_ids
                for fake_id in fake_pending_ids
            )
        except Exception as exc:
            cleanup_ok = False
            print(f"[FAIL] Cleanup error ({type(exc).__name__}): {exc}")

    failures += 0 if cleanup_ok else 1
    print(
        f"[{'PASS' if cleanup_ok else 'FAIL'}] Fake test records cleaned up "
        "and original files restored"
    )

    if failures:
        raise SystemExit(f"{failures} test(s) failed")
    print("All kb_store tests passed.")
