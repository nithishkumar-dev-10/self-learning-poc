# Reads and writes the knowledge base file (data/kb.json).

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from backend.config import KB_PATH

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

# Serializes add_entry() read-modify-write so concurrent requests cannot lose entries.
_WRITE_LOCK = threading.Lock()


class KBLoadError(ValueError):
    """Raised when data/kb.json exists but cannot be parsed into a valid list of entries."""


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
    kb_path = Path(KB_PATH)
    # Ensure the data/ directory exists before creating a temporary file inside it.
    kb_path.parent.mkdir(parents=True, exist_ok=True)

    # Create the temp file in the exact same folder as kb.json so os.replace()
    # stays on the same filesystem and swaps the file atomically in one step.
    # This prevents leaving a half-written, corrupted kb.json if power/process fails.
    fd, tmp_name = tempfile.mkstemp(
        prefix=".kb_",
        suffix=".tmp",
        dir=str(kb_path.parent),
    )
    tmp_path = Path(tmp_name)

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(entries, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.write("\n")
            # Flush Python's buffer and ask the OS to push bytes to disk before replacing.
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        os.replace(tmp_path, kb_path)
    except Exception:
        # Clean up the leftover temp file if writing or replacing failed.
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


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
    # cannot both read the old list and overwrite each other's entry.
    with _WRITE_LOCK:
        # Re-read from disk so duplicate checking sees the latest saved entries.
        entries = load_kb()
        existing_ids = {item.get("id") for item in entries}
        if entry["id"] in existing_ids:
            raise ValueError(
                f"Duplicate KB entry id '{entry['id']}'. Every entry must have a unique id."
            )

        saved_entry = dict(entry)
        entries.append(saved_entry)
        save_kb(entries)
        return saved_entry
