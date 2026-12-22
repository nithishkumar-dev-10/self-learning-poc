# Records what happens at every step of a Part B learning attempt (data/learn_log.json).

import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import LOG_PATH

# Keep step detail text short so the log stays readable and the JSON file stays small.
MAX_DETAIL_CHARS: int = 300

# One lock for both reads and writes: two runs logging at the same time must not
# read the old list and overwrite each other's steps.
_LOG_LOCK = threading.Lock()


def _now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _shorten(text: str, limit: int = MAX_DETAIL_CHARS) -> str:
    """Trim surrounding spaces and cut very long text so logs stay concise."""
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _read_log_unlocked() -> list[dict[str, Any]]:
    """Read all runs from disk. Caller must hold _LOG_LOCK."""
    log_path = Path(LOG_PATH)
    if not log_path.exists():
        # No log yet on first run: treat as an empty list, not an error.
        return []

    try:
        raw_text = log_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        # Refuse to continue on broken JSON so we do not overwrite existing runs.
        raise ValueError(
            f"Pipeline log file '{log_path}' contains invalid JSON at line "
            f"{exc.lineno}, column {exc.colno}. Fix or remove the file before logging again."
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"Could not read pipeline log file '{log_path}': {exc}") from exc

    if not isinstance(data, list):
        raise ValueError(
            f"Pipeline log file '{log_path}' must contain a JSON list of runs."
        )
    return data


def _write_log_unlocked(runs: list[dict[str, Any]]) -> None:
    """Safely write all runs to disk. Caller must hold _LOG_LOCK."""
    log_path = Path(LOG_PATH)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Temp file lives in data/ so os.replace() swaps it atomically on the same disk.
    fd, tmp_name = tempfile.mkstemp(
        prefix=".learn_log_",
        suffix=".tmp",
        dir=str(log_path.parent),
    )
    tmp_path = Path(tmp_name)

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(runs, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.write("\n")
            # Push Python's buffer and the OS cache to disk before the swap.
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, log_path)
    except Exception:
        # Do not leave a stray temp file behind if anything failed.
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _find_run_unlocked(runs: list[dict[str, Any]], run_id: str) -> dict[str, Any]:
    """Return the run with this run_id or raise a clear error. Caller must hold _LOG_LOCK."""
    for run in runs:
        if isinstance(run, dict) and run.get("run_id") == run_id:
            return run
    raise ValueError(f"No pipeline run found with run_id '{run_id}'.")


def start_run(question: str) -> str:
    """Create a new run record, append it to the log, and return its unique run_id."""
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    new_run: dict[str, Any] = {
        "run_id": run_id,
        "question": (question or "").strip(),
        "started_at": _now_iso(),
        "ended_at": None,
        "steps": [],
        "decision": None,
        "reason": None,
    }

    # Lock covers the full read-modify-write so concurrent runs cannot be lost.
    with _LOG_LOCK:
        runs = _read_log_unlocked()
        runs.append(new_run)
        _write_log_unlocked(runs)

    return run_id


def log_step(run_id: str, name: str, status: str, detail: str) -> None:
    """Append one step result to an existing run and save the log."""
    step: dict[str, Any] = {
        "name": _shorten(name, 80),
        "status": _shorten(status, 40),
        "detail": _shorten(detail),
        "time": _now_iso(),
    }

    with _LOG_LOCK:
        runs = _read_log_unlocked()
        run = _find_run_unlocked(runs, run_id)
        steps = run.setdefault("steps", [])
        steps.append(step)
        _write_log_unlocked(runs)


def end_run(run_id: str, decision: str, reason: str) -> None:
    """Mark a run as finished with its final decision and a short reason."""
    with _LOG_LOCK:
        runs = _read_log_unlocked()
        run = _find_run_unlocked(runs, run_id)
        run["ended_at"] = _now_iso()
        run["decision"] = _shorten(decision, 60)
        run["reason"] = _shorten(reason)
        _write_log_unlocked(runs)


def get_log() -> list[dict[str, Any]]:
    """Return all logged runs, newest last, read fresh from disk every call."""
    with _LOG_LOCK:
        return _read_log_unlocked()


if __name__ == "__main__":
    # Small smoke test: create a fake run, log three steps, end it, and print the log.
    fake_id = start_run("[smoke test] What is the TDS rate on rent?")
    log_step(fake_id, "gap_detector", "ok", "Fallback reply detected")
    log_step(fake_id, "scope_classifier", "ok", "is_tax=true, kb_useful=true, reason=general")
    log_step(fake_id, "research", "skipped", "Smoke test does not call the web")
    end_run(fake_id, "rejected", "Smoke test run, not a real learning attempt")
    print(json.dumps(get_log(), indent=2, ensure_ascii=False))
