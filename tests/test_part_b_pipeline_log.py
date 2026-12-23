# Offline tests for Part B Step 1: pipeline_log.py.
# Every run is stored in a temporary learn_log.json through the conftest fixture.

from pathlib import Path

import pytest

from backend import pipeline_log


def test_start_run_creates_complete_unfinished_record() -> None:
    """start_run creates a unique run record with empty steps and no ended_at yet."""
    run_one = pipeline_log.start_run("  What is TDS on rent?  ")
    run_two = pipeline_log.start_run("What is Section 80C?")

    assert run_one != run_two
    assert run_one.startswith("run_")

    runs = pipeline_log.get_log()
    assert len(runs) == 2

    first = runs[0]
    assert first["run_id"] == run_one
    assert first["question"] == "What is TDS on rent?"
    assert first["started_at"]
    assert first["ended_at"] is None
    assert first["steps"] == []
    assert first["decision"] is None
    assert first["reason"] is None


def test_log_step_appends_trimmed_step_and_end_run_finalizes() -> None:
    """log_step shortens long details; end_run stores the final decision and time."""
    run_id = pipeline_log.start_run("What is TDS on rent?")
    long_detail = "d" * (pipeline_log.MAX_DETAIL_CHARS + 50)
    pipeline_log.log_step(run_id, "gap_detector", "ok", long_detail)
    pipeline_log.log_step(run_id, "research", "empty", "No trusted sources found.")

    runs_before_end = pipeline_log.get_log()
    run_before_end = runs_before_end[0]
    assert len(run_before_end["steps"]) == 2
    first_step = run_before_end["steps"][0]
    assert set(first_step) == {"name", "status", "detail", "time"}
    assert first_step["name"] == "gap_detector"
    assert first_step["status"] == "ok"
    assert len(first_step["detail"]) == pipeline_log.MAX_DETAIL_CHARS
    assert first_step["detail"].endswith("…")
    assert first_step["time"]
    assert run_before_end["ended_at"] is None

    long_decision = "x" * 80
    long_reason = "r" * (pipeline_log.MAX_DETAIL_CHARS + 100)
    pipeline_log.end_run(run_id, long_decision, long_reason)

    finished = pipeline_log.get_log()[0]
    assert finished["ended_at"]
    assert len(finished["decision"]) == 60
    assert finished["decision"].endswith("…")
    assert len(finished["reason"]) == pipeline_log.MAX_DETAIL_CHARS
    assert finished["reason"].endswith("…")
    assert finished["run_id"] == run_id
    assert len(finished["steps"]) == 2


def test_multiple_runs_do_not_overwrite_each_others_steps() -> None:
    """Logging a step to one run keeps the other runs and their steps intact."""
    first_id = pipeline_log.start_run("First question")
    second_id = pipeline_log.start_run("Second question")

    pipeline_log.log_step(first_id, "validator", "rejected", "Bad number.")
    pipeline_log.log_step(second_id, "validator", "auto_add", "All claims supported.")
    pipeline_log.end_run(first_id, "rejected", "Rule check failed.")
    pipeline_log.end_run(second_id, "added", "Added to KB.")

    runs = pipeline_log.get_log()
    assert [run["run_id"] for run in runs] == [first_id, second_id]
    assert runs[0]["steps"][0]["name"] == "validator"
    assert runs[1]["steps"][0]["status"] == "auto_add"
    assert runs[0]["decision"] == "rejected"
    assert runs[1]["decision"] == "added"


def test_missing_log_file_reads_as_empty_list(tmp_path: Path) -> None:
    """No log file yet is a normal first-run state and returns []."""
    log_path = Path(pipeline_log.LOG_PATH)
    assert log_path.parent == tmp_path / "data"
    assert not log_path.exists()
    assert pipeline_log.get_log() == []


def test_invalid_or_non_list_log_raises_clear_error_without_overwrite(tmp_path: Path) -> None:
    """Broken log JSON raises a clear ValueError and is left unchanged."""
    log_path = tmp_path / "data" / "learn_log.json"
    log_path.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid JSON"):
        pipeline_log.start_run("Should not overwrite corrupt log")
    assert log_path.read_text(encoding="utf-8") == "{not valid json"

    log_path.write_text('{"not": "a list"}', encoding="utf-8")
    with pytest.raises(ValueError, match="JSON list"):
        pipeline_log.get_log()
    assert log_path.read_text(encoding="utf-8") == '{"not": "a list"}'


def test_unknown_run_id_raises_clear_value_error() -> None:
    """Logging a step or ending a run with an unknown id never creates a record."""
    pipeline_log.start_run("Existing question")

    with pytest.raises(ValueError, match="No pipeline run found"):
        pipeline_log.log_step("run_missing", "research", "ok", "detail")
    with pytest.raises(ValueError, match="No pipeline run found"):
        pipeline_log.end_run("run_missing", "rejected", "reason")

    runs = pipeline_log.get_log()
    assert len(runs) == 1
    assert runs[0]["steps"] == []
    assert runs[0]["ended_at"] is None
