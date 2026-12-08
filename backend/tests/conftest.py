import json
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


@pytest.fixture
def multipass_task(tmp_app_data, monkeypatch):
    """Seed an isolated task and selected evidence for the supplementary passes."""
    from sqlmodel import Session, select

    from app.db import get_engine, init_db
    from app.models.entities import (
        GenerationTask, ModelConfig, Project, Requirement, TaskCitation, TaskRetrievalCheckpoint,
    )
    from app.services.prompts_seed import seed_default_prompts
    from app.services.test_points import create_checkpoint

    def reject_real_chat(**_kwargs):
        pytest.fail("Supplementary pass attempted to call a real model")

    monkeypatch.setattr("app.services.pipeline.common.chat_completion", reject_real_chat)
    init_db()
    with Session(get_engine()) as session:
        seed_default_prompts(session)

    def seed(
        session: Session,
        *,
        status: str,
        granularity: str = "standard",
        with_evidence: bool = True,
        confirmed_points: bool = False,
    ):
        project = session.exec(select(Project)).first()
        requirement = Requirement(title="订单撤回", description="核对订单状态下的撤回行为", project_id=project.id)
        model = ModelConfig(name="multipass", base_url="https://mock.invalid", api_key="test", model_name="mock")
        session.add_all([requirement, model])
        session.flush()
        task = GenerationTask(
            requirement_id=requirement.id, model_id=model.id, project_id=project.id,
            status=status, generation_granularity=granularity,
        )
        session.add(task)
        session.flush()
        hidden = TaskCitation(task_id=task.id, citation_type="external", title="不相干", path="excluded.md")
        allowed = TaskCitation(
            task_id=task.id, citation_type="external", title="撤回细则", path="rules.md",
            content_excerpt="只有活动订单可以撤回。",
        )
        session.add_all([hidden, allowed])
        session.flush()
        hits = [{
            "task_citation_id": allowed.id, "title": allowed.title, "path": allowed.path,
            "chunk_id": "allowed-evidence", "content": allowed.content_excerpt,
        }] if with_evidence else []
        selected = [allowed.id] if with_evidence else []
        retrieval = TaskRetrievalCheckpoint(
            task_id=task.id, status="confirmed",
            selected_citation_ids_json=json.dumps(selected),
            supplemental_text="人工确认约束",
            retrieval_json=json.dumps({"context": {"citations": hits, "external_hits": hits}}),
        )
        session.add(retrieval)
        session.flush()
        if confirmed_points:
            checkpoint = create_checkpoint(session, task, retrieval, [{
                "stable_key": "TP-001", "title": "撤回活动订单", "verification_goal": "检查撤回状态",
                "dimension": "positive", "priority": "P0", "sort_order": 0, "citation_ids": selected,
            }])
            checkpoint.status = "confirmed"
            session.add(checkpoint)
        session.commit()
        return task, requirement, allowed.id

    return seed
