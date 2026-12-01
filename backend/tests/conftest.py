import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Some test modules import app.main during collection, which initializes the
# database before per-test fixtures run.  Point both application data and
# Python's temp directory at an ignored workspace path before collection so a
# test run can never migrate or seed the developer's real data/ directory.
def _resolve_session_root() -> Path:
    cache_dir = BACKEND_ROOT / ".pytest_cache"
    # Separate exec/container PID namespaces can both report the same PID.
    # Never let one pytest session clean another session's database files.
    session_name = f"casegen-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        probe = cache_dir / f"probe-{session_name}"
        probe.mkdir(parents=True, exist_ok=True)
        probe.rmdir()
        return cache_dir / session_name
    except Exception:
        return Path(tempfile.gettempdir()) / "casegen_pytest_cache" / session_name


_PYTEST_SESSION_ROOT = _resolve_session_root()


def pytest_sessionstart(session):
    data_dir = _PYTEST_SESSION_ROOT / "data"
    temp_dir = _PYTEST_SESSION_ROOT / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    os.environ["APP_DATA_DIR"] = str(data_dir)
    # Keep the production default (~/.casegen/agent-workspace) out of tests:
    # an empty value makes agent_workspace_root() follow the temp APP_DATA_DIR.
    os.environ["AGENT_WORKSPACE_ROOT"] = ""
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(temp_dir)
    tempfile.tempdir = str(temp_dir)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_PYTEST_SESSION_ROOT, ignore_errors=True)


@pytest.fixture
def tmp_app_data(tmp_path, monkeypatch):
    """Point app data paths at a temporary directory and reset the DB engine."""
    from app import config
    from app.db import reset_engine

    data_dir = tmp_path / "data"
    raw_dir = data_dir / "raw" / "sources"
    meta_dir = data_dir / "meta"
    db_path = meta_dir / "app.db"

    monkeypatch.setenv("APP_DATA_DIR", str(data_dir))
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "RAW_DIR", raw_dir)
    monkeypatch.setattr(config, "META_DIR", meta_dir)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    # Legacy workflow tests predate authentication.  They explicitly use the
    # test-only compatibility switch; auth-specific tests turn this back on
    # with monkeypatch.setattr(config, "AUTH_ENABLED", True).
    monkeypatch.setattr(config, "AUTH_ENABLED", False)

    reset_engine()
    yield data_dir
    reset_engine()
