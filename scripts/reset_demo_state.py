# Restores the demo to a deterministic starting point.
#
# Before resetting anything, this script checks data/kb.seed.json: it must
# exist, be valid JSON, contain a list, and hold exactly 12 entries (by default).
#
# Run from the project root:
#   venv/bin/python scripts/reset_demo_state.py
#   venv/bin/python scripts/reset_demo_state.py --no-archive
#   venv/bin/python scripts/reset_demo_state.py --check-count 12
#
# Archives are saved under data/demo_archives/ as timestamped copies of the
# existing kb.json, pending.json, and learn_log.json (when those files exist).
# Then kb.json is atomically restored from kb.seed.json, and pending.json and
# learn_log.json are reset to empty JSON lists.

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Paths are relative to the project root; run this script from there.
DATA_DIR: Path = Path("data")
SEED_PATH: Path = DATA_DIR / "kb.seed.json"
KB_PATH: Path = DATA_DIR / "kb.json"
PENDING_PATH: Path = DATA_DIR / "pending.json"
LOG_PATH: Path = DATA_DIR / "learn_log.json"
DEFAULT_ARCHIVE_DIR: Path = DATA_DIR / "demo_archives"
DEFAULT_CHECK_COUNT: int = 12


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text beside the target, flush it, then swap it in atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)

    # The temp file sits in the same folder so os.replace() is atomic.
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temp_path = Path(temp_name)

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temp_file:
            temp_file.write(text)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, path)
    except Exception:
        # Do not leave a half-written temp file behind if anything failed.
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)
        raise


def _load_and_validate_seed(
    seed_path: Path, expected_count: int
) -> tuple[str, list[Any]]:
    """Return the raw seed text and parsed list, or raise a clear error."""
    if not seed_path.is_file():
        raise FileNotFoundError(
            f"Seed snapshot not found at '{seed_path}'. "
            "Create data/kb.seed.json before resetting the demo."
        )

    try:
        seed_text = seed_path.read_text(encoding="utf-8")
        seed_entries = json.loads(seed_text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Seed snapshot '{seed_path}' is not valid JSON "
            f"(line {exc.lineno}, column {exc.colno}: {exc.msg})."
        ) from exc
    except OSError as exc:
        raise OSError(f"Could not read seed snapshot '{seed_path}': {exc}") from exc

    if not isinstance(seed_entries, list):
        raise ValueError(
            f"Seed snapshot '{seed_path}' must contain a JSON list of entries."
        )
    if len(seed_entries) != expected_count:
        raise ValueError(
            f"Seed snapshot '{seed_path}' must contain exactly {expected_count} entries, "
            f"but found {len(seed_entries)}."
        )

    return seed_text, seed_entries


def _archive_existing_files(archive_dir: Path) -> dict[str, str]:
    """Copy existing state files into timestamped archive paths."""
    archive_dir = Path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    archived: dict[str, str] = {}
    for source in (KB_PATH, PENDING_PATH, LOG_PATH):
        if not source.exists():
            continue
        # Keep the original name and add a UTC timestamp so each archive is unique.
        destination = archive_dir / f"{source.stem}_{timestamp}{source.suffix}"
        shutil.copy2(source, destination)
        archived[source.name] = str(destination)

    return archived


def _reset_demo_state(
    archive: bool, archive_dir: Path, expected_count: int
) -> dict[str, Any]:
    """Validate the seed, optionally archive state, then perform the reset."""
    seed_path = SEED_PATH
    seed_text, seed_entries = _load_and_validate_seed(seed_path, expected_count)

    archived_files: dict[str, str] = {}
    if archive:
        # Archive before changing anything so a failed reset can still be undone.
        archived_files = _archive_existing_files(archive_dir)

    # Restore kb.json exactly from the seed text using an atomic swap.
    _atomic_write_text(KB_PATH, seed_text)

    # Reset the pending review queue and pipeline log to empty JSON lists.
    _atomic_write_text(PENDING_PATH, json.dumps([], indent=2) + "\n")
    _atomic_write_text(LOG_PATH, json.dumps([], indent=2) + "\n")

    return {
        "status": "ok",
        "kb_count": len(seed_entries),
        "expected_count": expected_count,
        "seed_path": str(seed_path),
        "kb_path": str(KB_PATH),
        "pending_path": str(PENDING_PATH),
        "learn_log_path": str(LOG_PATH),
        "archive_enabled": archive,
        "archive_dir": str(Path(archive_dir)) if archive else None,
        "archived_files": archived_files,
    }


def reset_demo_state(
    archive: bool = True,
    archive_dir: Path = Path("data/demo_archives"),
) -> dict[str, Any]:
    """Restore the original 12-entry KB and clear the pending queue and log.

    Raises FileNotFoundError or ValueError if data/kb.seed.json is missing,
    is not valid JSON, is not a list, or does not contain 12 entries.
    """
    return _reset_demo_state(archive, archive_dir, DEFAULT_CHECK_COUNT)


def main(argv: list[str] | None = None) -> int:
    """Parse CLI flags and run the reset, printing JSON on success."""
    parser = argparse.ArgumentParser(
        description="Reset the self-learning demo to the kb.seed.json snapshot."
    )
    archive_group = parser.add_mutually_exclusive_group()
    archive_group.add_argument(
        "--archive",
        dest="archive",
        action="store_true",
        help="Archive existing state files before resetting (default).",
    )
    archive_group.add_argument(
        "--no-archive",
        dest="archive",
        action="store_false",
        help="Reset without saving timestamped archive copies.",
    )
    parser.set_defaults(archive=True)
    parser.add_argument(
        "--check-count",
        type=int,
        default=DEFAULT_CHECK_COUNT,
        metavar="N",
        help="Expected number of entries in data/kb.seed.json (default: 12).",
    )
    args = parser.parse_args(argv)

    if args.check_count < 0:
        parser.error("--check-count must be zero or greater.")

    try:
        result = _reset_demo_state(
            archive=args.archive,
            archive_dir=DEFAULT_ARCHIVE_DIR,
            expected_count=args.check_count,
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Demo reset failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
