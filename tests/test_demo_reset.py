# Offline tests for scripts/reset_demo_state.py.
# Each test runs inside tmp_path with copies of the real seed snapshot; the
# repository's data/ files are never modified.

import json
from pathlib import Path
import shutil

import pytest

from scripts import reset_demo_state as reset_module

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REAL_SEED_PATH = PROJECT_ROOT / "data" / "kb.seed.json"


@pytest.fixture
def reset_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Create an isolated data folder with a copy of the real 12-entry seed."""
    assert REAL_SEED_PATH.is_file(), "data/kb.seed.json must exist for these tests"

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    seed_path = data_dir / "kb.seed.json"
    shutil.copy2(REAL_SEED_PATH, seed_path)

    kb_path = data_dir / "kb.json"
    pending_path = data_dir / "pending.json"
    log_path = data_dir / "learn_log.json"
    archive_dir = data_dir / "demo_archives"

    # The script uses relative "data/..." paths from the project root, so
    # both chdir and the module constants are redirected to tmp_path.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(reset_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(reset_module, "SEED_PATH", seed_path)
    monkeypatch.setattr(reset_module, "KB_PATH", kb_path)
    monkeypatch.setattr(reset_module, "PENDING_PATH", pending_path)
    monkeypatch.setattr(reset_module, "LOG_PATH", log_path)
    monkeypatch.setattr(reset_module, "DEFAULT_ARCHIVE_DIR", archive_dir)

    return {
        "data_dir": data_dir,
        "seed": seed_path,
        "kb": kb_path,
        "pending": pending_path,
        "log": log_path,
        "archives": archive_dir,
    }


def _seed_entries(reset_env: dict[str, Path]) -> list[dict]:
    """Read the isolated seed snapshot as a fresh list of entries."""
    return json.loads(reset_env["seed"].read_text(encoding="utf-8"))


def _write_mutated_state(reset_env: dict[str, Path]) -> None:
    """Simulate demo drift: an extra learned KB entry, pending item, and log run."""
    entries = _seed_entries(reset_env)
    entries.append(
        {
            "id": "kb_999",
            "topic": "Demo gap topic",
            "content": "A learned entry that should disappear after reset.",
            "sources": ["https://www.incometax.gov.in/w/demo"],
            "added_at": "2026-01-01T00:00:00+00:00",
            "added_by": "auto",
        }
    )
    reset_env["kb"].write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    reset_env["pending"].write_text(
        json.dumps([{"id": "pend_001", "status": "pending"}], indent=2) + "\n",
        encoding="utf-8",
    )
    reset_env["log"].write_text(
        json.dumps([{"run_id": "run_001", "decision": "added"}], indent=2) + "\n",
        encoding="utf-8",
    )


def test_reset_restores_exact_12_seed_entries_and_archives_old_state(
    reset_env: dict[str, Path],
) -> None:
    """Reset restores exact seed entries and clears pending/log after archiving."""
    _write_mutated_state(reset_env)
    mutated_kb_text = reset_env["kb"].read_text(encoding="utf-8")
    mutated_pending_text = reset_env["pending"].read_text(encoding="utf-8")
    mutated_log_text = reset_env["log"].read_text(encoding="utf-8")
    seed_text = reset_env["seed"].read_text(encoding="utf-8")
    seed_entries = _seed_entries(reset_env)

    result = reset_module.reset_demo_state(archive=True)

    assert result["status"] == "ok"
    assert result["kb_count"] == 12
    assert result["expected_count"] == 12
    assert result["archive_enabled"] is True
    assert Path(result["archive_dir"]).resolve() == reset_env["archives"].resolve()
    assert set(result["archived_files"]) == {"kb.json", "pending.json", "learn_log.json"}

    # The mutated state was archived before being overwritten.
    for original_name, archived_path_str in result["archived_files"].items():
        archived_path = Path(archived_path_str)
        assert archived_path.is_file()
        assert archived_path.parent.resolve() == reset_env["archives"].resolve()
        original_text = {
            "kb.json": mutated_kb_text,
            "pending.json": mutated_pending_text,
            "learn_log.json": mutated_log_text,
        }[original_name]
        assert archived_path.read_text(encoding="utf-8") == original_text

    # kb.json exactly matches the seed snapshot, including the 12 seed ids.
    assert reset_env["kb"].read_text(encoding="utf-8") == seed_text
    restored = json.loads(reset_env["kb"].read_text(encoding="utf-8"))
    assert restored == seed_entries
    assert len(restored) == 12
    assert [entry["id"] for entry in restored] == [f"kb_{i:03d}" for i in range(1, 13)]
    assert all(entry["added_by"] == "seed" for entry in restored)
    assert all(entry["topic"] != "Demo gap topic" for entry in restored)

    assert json.loads(reset_env["pending"].read_text(encoding="utf-8")) == []
    assert json.loads(reset_env["log"].read_text(encoding="utf-8")) == []


def test_reset_without_archive_and_with_custom_archive_directory(
    reset_env: dict[str, Path], tmp_path: Path
) -> None:
    """--no-archive writes no copies; an explicit archive_dir stores copies there."""
    _write_mutated_state(reset_env)
    seed_entries = _seed_entries(reset_env)

    no_archive = reset_module.reset_demo_state(archive=False)
    assert no_archive["status"] == "ok"
    assert no_archive["archive_enabled"] is False
    assert no_archive["archive_dir"] is None
    assert no_archive["archived_files"] == {}
    assert not reset_env["archives"].exists()
    assert json.loads(reset_env["kb"].read_text(encoding="utf-8")) == seed_entries
    assert json.loads(reset_env["pending"].read_text(encoding="utf-8")) == []
    assert json.loads(reset_env["log"].read_text(encoding="utf-8")) == []

    # Mutate again, then reset with a custom archive folder.
    _write_mutated_state(reset_env)
    custom_archive_dir = tmp_path / "custom_archives"
    custom = reset_module.reset_demo_state(
        archive=True, archive_dir=custom_archive_dir
    )
    assert custom["archive_enabled"] is True
    assert custom["archive_dir"] == str(custom_archive_dir)
    assert set(custom["archived_files"]) == {"kb.json", "pending.json", "learn_log.json"}
    for archived_path_str in custom["archived_files"].values():
        assert Path(archived_path_str).parent == custom_archive_dir
        assert Path(archived_path_str).is_file()
    assert json.loads(reset_env["kb"].read_text(encoding="utf-8")) == seed_entries


@pytest.mark.parametrize(
    ("seed_mode", "expected_error", "message_part"),
    [
        ("missing", FileNotFoundError, "Seed snapshot not found"),
        ("invalid_json", ValueError, "not valid JSON"),
        ("not_list", ValueError, "must contain a JSON list"),
        ("wrong_count", ValueError, "must contain exactly 12 entries"),
    ],
)
def test_reset_fails_loudly_on_bad_seed_and_changes_nothing(
    reset_env: dict[str, Path],
    seed_mode: str,
    expected_error: type[Exception],
    message_part: str,
) -> None:
    """A missing/invalid/wrong-size seed fails before archiving or writing state."""
    seed_entries = _seed_entries(reset_env)
    _write_mutated_state(reset_env)
    original_kb_text = reset_env["kb"].read_text(encoding="utf-8")
    original_pending_text = reset_env["pending"].read_text(encoding="utf-8")
    original_log_text = reset_env["log"].read_text(encoding="utf-8")

    if seed_mode == "missing":
        reset_env["seed"].unlink()
    elif seed_mode == "invalid_json":
        reset_env["seed"].write_text("{not valid json", encoding="utf-8")
    elif seed_mode == "not_list":
        reset_env["seed"].write_text(json.dumps({"kb": seed_entries}), encoding="utf-8")
    elif seed_mode == "wrong_count":
        reset_env["seed"].write_text(json.dumps(seed_entries[:11]), encoding="utf-8")

    with pytest.raises(expected_error, match=message_part):
        reset_module.reset_demo_state(archive=True)

    # Validation happens before archive/write, so all files and folders are untouched.
    assert reset_env["kb"].read_text(encoding="utf-8") == original_kb_text
    assert reset_env["pending"].read_text(encoding="utf-8") == original_pending_text
    assert reset_env["log"].read_text(encoding="utf-8") == original_log_text
    assert not reset_env["archives"].exists()


def test_cli_no_archive_succeeds_and_wrong_check_count_fails_cleanly(
    reset_env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI parses --no-archive/--check-count, prints JSON, and reports errors on stderr."""
    _write_mutated_state(reset_env)
    seed_entries = _seed_entries(reset_env)

    exit_code = reset_module.main(["--no-archive", "--check-count", "12"])
    captured = capsys.readouterr()
    assert exit_code == 0
    printed = json.loads(captured.out)
    assert printed["status"] == "ok"
    assert printed["expected_count"] == 12
    assert printed["archive_enabled"] is False
    assert json.loads(reset_env["kb"].read_text(encoding="utf-8")) == seed_entries
    assert not reset_env["archives"].exists()

    # Snapshot the reset state, then ask for the wrong expected count.
    before_failure = {
        "kb": reset_env["kb"].read_text(encoding="utf-8"),
        "pending": reset_env["pending"].read_text(encoding="utf-8"),
        "log": reset_env["log"].read_text(encoding="utf-8"),
    }
    failed_code = reset_module.main(["--check-count", "11"])
    failed_output = capsys.readouterr()
    assert failed_code == 1
    assert failed_output.out == ""
    assert "Demo reset failed:" in failed_output.err
    assert "exactly 11 entries" in failed_output.err
    assert reset_env["kb"].read_text(encoding="utf-8") == before_failure["kb"]
    assert reset_env["pending"].read_text(encoding="utf-8") == before_failure["pending"]
    assert reset_env["log"].read_text(encoding="utf-8") == before_failure["log"]
    assert not reset_env["archives"].exists()

    # --archive and --no-archive are mutually exclusive.
    with pytest.raises(SystemExit) as exited:
        reset_module.main(["--archive", "--no-archive"])
    assert exited.value.code == 2
