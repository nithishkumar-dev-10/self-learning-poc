# Shared pytest setup for the Part B offline test suite.
#
# Every test gets temporary JSON files for the KB, pending queue, pipeline log,
# and search cache. The real files under data/ are never touched.

import os
from pathlib import Path

import pytest

# Project root and .env location.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# When there is no local .env, provide harmless dummy settings so collecting the
# offline tests does not fail at import time. Never print or use these for calls.
if not (PROJECT_ROOT / ".env").is_file():
    os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
    os.environ.setdefault("MODEL_NAME", "test-gemini-model")
    os.environ.setdefault("TAVILY_API_KEY", "")

# Import after the optional test-only environment defaults above.
from backend import config, kb_store, learner, pipeline_log  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_part_b_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Point all storage modules at fresh temporary files and clear learner state."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    kb_path = data_dir / "kb.json"
    pending_path = data_dir / "pending.json"
    log_path = data_dir / "learn_log.json"
    cache_path = data_dir / "search_cache.json"

    # Modules that imported path constants by value need their own attributes patched.
    monkeypatch.setattr(config, "KB_PATH", kb_path)
    monkeypatch.setattr(config, "PENDING_PATH", pending_path)
    monkeypatch.setattr(config, "LOG_PATH", log_path)
    monkeypatch.setattr(config, "CACHE_PATH", cache_path)

    monkeypatch.setattr(kb_store, "KB_PATH", kb_path)
    monkeypatch.setattr(kb_store, "PENDING_PATH", pending_path)
    monkeypatch.setattr(pipeline_log, "LOG_PATH", log_path)

    # The learner guards are intentionally in-memory state. Clear them so a
    # failed or in-flight run in one test cannot affect the next test.
    with learner._GUARD_LOCK:
        learner._IN_FLIGHT.clear()
        learner._FAILED_AT.clear()

    yield {
        "data_dir": data_dir,
        "kb": kb_path,
        "pending": pending_path,
        "log": log_path,
        "cache": cache_path,
    }

    with learner._GUARD_LOCK:
        learner._IN_FLIGHT.clear()
        learner._FAILED_AT.clear()
