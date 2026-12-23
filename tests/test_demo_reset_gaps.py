# Additional offline tests for scripts/reset_demo_state.py and seed integrity.
# Every test runs in tmp_path with a copy of the real seed snapshot; the
# repository's real data/ files are only ever read (never modified).

from datetime import datetime
import json
from pathlib import Path
import shutil
from typing import Any
from urllib.parse import urlparse

import pytest

from backend import config
from scripts import reset_demo_state as reset_module

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REAL_SEED_PATH = PROJECT_ROOT / "data" / "kb.seed.json"
REQUIRED_ENTRY_FIELDS = {
    "id",
    "topic",
    "content",
    "sources",
    "added_at",
    "added_by",
}


@pytest.fixture
def reset_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Create an isolated data folder with a copy of the real seed snapshot."""
    assert REAL_SEED_PATH.is_file(), "data/kb.seed.json must exist for these tests"

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    seed_path = data_dir / "kb.seed.json"
    shutil.copy2(REAL_SEED_PATH, seed_path)

    kb_path = data_dir / "kb.json"
    pending_path = data_dir / "pending.json"
    log_path = data_dir / "learn_log.json"
    cache_path = data_dir / "search_cache.json"
    archive_dir = data_dir / "demo_archives"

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
        "cache": cache_path,
        "archives": archive_dir,
    }


def test_real_seed_snapshot_has_twelve_valid_unique_entries() -> None:
    """The real seed snapshot contains 12 complete, unique, trusted entries."""
    seed_text = REAL_SEED_PATH.read_text(encoding="utf-8")
    entries = json.loads(seed_text)

    assert isinstance(entries, list)
    assert len(entries) == 12
    assert [entry["id"] for entry in entries] == [
        f"kb_{index:03d}" for index in range(1, 13)
    ]

    trusted_domains = {
        domain.strip().lower().rstrip(".")
        for domain in config.TRUSTED_DOMAINS
    }
    topics: list[str] = []
    contents: list[str] = []
    for entry in entries:
        assert isinstance(entry, dict)
        assert REQUIRED_ENTRY_FIELDS <= set(entry), entry.get("id")
        for field in ("id", "topic", "content", "added_at", "added_by"):
            value = entry[field]
            assert isinstance(value, str) and value.strip(), (entry.get("id"), field)
        assert entry["added_by"] == "seed"
        assert 0 < len(entry["content"]) <= 600
        assert datetime.fromisoformat(entry["added_at"])
        sources = entry["sources"]
        assert isinstance(sources, list) and sources
        for url in sources:
            assert isinstance(url, str)
            parsed = urlparse(url)
            assert parsed.scheme in ("http", "https")
            assert (parsed.hostname or "").lower().rstrip(".") in trusted_domains
        topics.append(entry["topic"].strip().lower())
        contents.append(entry["content"].strip().lower())

    assert len(set(topics)) == 12
    assert len(set(contents)) == 12
    # Reading the seed must not have changed it.
    assert REAL_SEED_PATH.read_text(encoding="utf-8") == seed_text


def test_reset_archives_corrupt_state_and_leaves_cache_and_seed_untouched(
    reset_env: dict[str, Path],
) -> None:
    """Corrupt state files are archived byte-for-byte and replaced cleanly."""
    reset_env["kb"].write_text("{corrupt kb bytes", encoding="utf-8")
    reset_env["pending"].write_text("not json pending", encoding="utf-8")
    reset_env["log"].write_text("not json log", encoding="utf-8")
    cache_text = json.dumps({"cached query||domains": []}) + "\n"
    reset_env["cache"].write_text(cache_text, encoding="utf-8")
    seed_text = reset_env["seed"].read_text(encoding="utf-8")

    result = reset_module.reset_demo_state(
        archive=True, archive_dir=reset_env["archives"]
    )

    assert result["status"] == "ok"
    assert set(result["archived_files"]) == {"kb.json", "pending.json", "learn_log.json"}
    assert (
        Path(result["archived_files"]["kb.json"]).read_text(encoding="utf-8")
        == "{corrupt kb bytes"
    )
    assert (
        Path(result["archived_files"]["pending.json"]).read_text(encoding="utf-8")
        == "not json pending"
    )
    assert (
        Path(result["archived_files"]["learn_log.json"]).read_text(encoding="utf-8")
        == "not json log"
    )

    assert reset_env["kb"].read_text(encoding="utf-8") == seed_text
    assert json.loads(reset_env["pending"].read_text(encoding="utf-8")) == []
    assert json.loads(reset_env["log"].read_text(encoding="utf-8")) == []
    assert reset_env["cache"].read_text(encoding="utf-8") == cache_text
    assert reset_env["seed"].read_text(encoding="utf-8") == seed_text


def test_reset_with_missing_state_files_archives_only_existing_files(
    reset_env: dict[str, Path],
) -> None:
    """Absent KB/pending/log files are skipped in the archive and recreated."""
    assert not reset_env["kb"].exists()
    assert not reset_env["pending"].exists()
    assert not reset_env["log"].exists()
    reset_env["log"].write_text('[{"run_id": "run_only_log"}]\n', encoding="utf-8")
    seed_text = reset_env["seed"].read_text(encoding="utf-8")

    result = reset_module.reset_demo_state(
        archive=True, archive_dir=reset_env["archives"]
    )

    assert result["status"] == "ok"
    assert set(result["archived_files"]) == {"learn_log.json"}
    archived_log = Path(result["archived_files"]["learn_log.json"])
    assert archived_log.read_text(encoding="utf-8") == '[{"run_id": "run_only_log"}]\n'
    assert len(list(archived_log.parent.iterdir())) == 1
    assert reset_env["kb"].read_text(encoding="utf-8") == seed_text
    assert json.loads(reset_env["pending"].read_text(encoding="utf-8")) == []
    assert json.loads(reset_env["log"].read_text(encoding="utf-8")) == []

    # With no state files at all, nothing is archived and reset still succeeds.
    reset_env["kb"].unlink()
    reset_env["pending"].unlink()
    reset_env["log"].unlink()
    empty_archive_dir = reset_env["data_dir"] / "empty_archives"
    empty_result = reset_module.reset_demo_state(
        archive=True, archive_dir=empty_archive_dir
    )
    assert empty_result["status"] == "ok"
    assert empty_result["archived_files"] == {}
    assert empty_archive_dir.is_dir()
    assert list(empty_archive_dir.iterdir()) == []
    assert reset_env["kb"].read_text(encoding="utf-8") == seed_text


def test_repeated_resets_create_distinct_archives_without_overwriting(
    reset_env: dict[str, Path],
) -> None:
    """Each reset writes new timestamped archive files and keeps earlier copies."""
    reset_env["kb"].write_text('{"kb": "first-mutation"}\n', encoding="utf-8")
    reset_env["pending"].write_text('{"pending": "first-mutation"}\n', encoding="utf-8")
    reset_env["log"].write_text('{"log": "first-mutation"}\n', encoding="utf-8")

    first = reset_module.reset_demo_state(
        archive=True, archive_dir=reset_env["archives"]
    )
    first_paths = {name: Path(path) for name, path in first["archived_files"].items()}
    first_contents = {
        name: path.read_text(encoding="utf-8") for name, path in first_paths.items()
    }

    reset_env["kb"].write_text('{"kb": "second-mutation"}\n', encoding="utf-8")
    reset_env["pending"].write_text('{"pending": "second-mutation"}\n', encoding="utf-8")
    reset_env["log"].write_text('{"log": "second-mutation"}\n', encoding="utf-8")

    second = reset_module.reset_demo_state(
        archive=True, archive_dir=reset_env["archives"]
    )
    second_paths = {name: Path(path) for name, path in second["archived_files"].items()}

    for name in ("kb.json", "pending.json", "learn_log.json"):
        assert first_paths[name] != second_paths[name]
        assert first_paths[name].is_file()
        assert second_paths[name].is_file()
        assert first_paths[name].read_text(encoding="utf-8") == first_contents[name]
        assert "second-mutation" in second_paths[name].read_text(encoding="utf-8")

    archive_files = list(reset_env["archives"].iterdir())
    assert len(archive_files) == 6


def test_reset_atomic_write_failure_leaves_state_files_unchanged(
    reset_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed os.replace leaves all original state files untouched."""
    reset_env["kb"].write_text('[{"id": "old_kb"}]\n', encoding="utf-8")
    reset_env["pending"].write_text('[{"id": "old_pending"}]\n', encoding="utf-8")
    reset_env["log"].write_text('[{"id": "old_log"}]\n', encoding="utf-8")
    originals = {
        path: path.read_text(encoding="utf-8")
        for path in (reset_env["kb"], reset_env["pending"], reset_env["log"])
    }

    def failing_replace(src: Any, dst: Any) -> None:
        raise OSError("simulated atomic replace failure")

    monkeypatch.setattr(reset_module.os, "replace", failing_replace)

    with pytest.raises(OSError, match="simulated atomic replace failure"):
        reset_module.reset_demo_state(
            archive=True, archive_dir=reset_env["archives"]
        )

    for path, original in originals.items():
        assert path.read_text(encoding="utf-8") == original
    for path in originals:
        assert list(path.parent.glob(f".{path.name}.*.tmp")) == []
    # Archiving happened before the failed KB write, so the old state is safe there.
    archived = list(reset_env["archives"].iterdir())
    assert len(archived) == 3


def test_cli_negative_count_errors_and_zero_count_fails_cleanly(
    reset_env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """Negative --check-count exits 2; zero is accepted then fails seed count."""
    reset_env["kb"].write_text('[{"id": "old"}]\n', encoding="utf-8")
    original_kb = reset_env["kb"].read_text(encoding="utf-8")

    with pytest.raises(SystemExit) as exited:
        reset_module.main(["--check-count", "-1"])
    assert exited.value.code == 2
    captured = capsys.readouterr()
    assert "must be zero or greater" in captured.err
    assert reset_env["kb"].read_text(encoding="utf-8") == original_kb
    assert not reset_env["archives"].exists()

    exit_code = reset_module.main(["--no-archive", "--check-count", "0"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "Demo reset failed:" in captured.err
    assert "exactly 0 entries" in captured.err
    assert reset_env["kb"].read_text(encoding="utf-8") == original_kb
    assert not reset_env["pending"].exists()
    assert not reset_env["log"].exists()
    assert not reset_env["archives"].exists()


@pytest.mark.parametrize("failing_destination", ["pending.json", "learn_log.json"])
def test_failed_second_or_third_replace_restores_all_state_files(
    reset_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    failing_destination: str,
) -> None:
    """A partial replace rolls back already-replaced files and leaves no temp files."""
    reset_env["kb"].write_text('[{"id": "old_kb"}]\n', encoding="utf-8")
    reset_env["pending"].write_text('[{"id": "old_pending"}]\n', encoding="utf-8")
    reset_env["log"].write_text('[{"id": "old_log"}]\n', encoding="utf-8")
    originals = {
        path: path.read_text(encoding="utf-8")
        for path in (reset_env["kb"], reset_env["pending"], reset_env["log"])
    }

    real_replace = reset_module.os.replace
    failure = {"used": False}

    def fail_selected_replace(src: Any, dst: Any) -> None:
        dst_path = Path(dst)
        if (
            not failure["used"]
            and dst_path.name == failing_destination
            and dst_path.parent == reset_env["data_dir"]
        ):
            failure["used"] = True
            raise OSError(f"simulated replace failure for {failing_destination}")
        real_replace(src, dst)

    monkeypatch.setattr(reset_module.os, "replace", fail_selected_replace)

    with pytest.raises(
        OSError, match=f"simulated replace failure for {failing_destination}"
    ):
        reset_module.reset_demo_state(
            archive=True, archive_dir=reset_env["archives"]
        )

    assert failure["used"] is True
    for path, original in originals.items():
        assert path.read_text(encoding="utf-8") == original
    for path in originals:
        assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_default_archive_dir_uses_configured_constant(
    reset_env: dict[str, Path],
) -> None:
    """Omitting archive_dir resolves the current DEFAULT_ARCHIVE_DIR setting."""
    reset_env["kb"].write_text('[{"id": "old_kb"}]\n', encoding="utf-8")

    result = reset_module.reset_demo_state(archive=True)

    assert result["status"] == "ok"
    assert set(result["archived_files"]) == {"kb.json"}
    archived = Path(result["archived_files"]["kb.json"])
    assert archived.parent == reset_env["archives"]
    assert archived.read_text(encoding="utf-8") == '[{"id": "old_kb"}]\n'
