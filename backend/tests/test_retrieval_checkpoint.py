import json
import json
import time

import threading
import pytest

from fastapi import BackgroundTasks
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db import get_engine
from app.main import create_app
from app.models.entities import CaseDraft, GenerationTask, TaskCitation, TaskRetrievalCheckpoint, TestPoint as PointRow, TestPointCitation as PointCitationRow
from app.services.pipeline.context import _citations_for_point
from app.services.task_citations import effective_citation_counts, effective_task_citations
from app.services.test_points import validate_point_inputs
from app.services.knowledge_providers import KnowledgeHit, ProjectKnowledgeSearchResult


def _model(client: TestClient) -> int:
    response = client.post(
        "/api/models",
        json={
            "name": "checkpoint-model",
            "base_url": "https://example.test/v1",
            "api_key": "sk-test",
            "model_name": "fake",
            "is_default": True,
        },
    )
    assert response.status_code == 200
    return response.json()["id"]


def _task(client: TestClient, model_id: int | None = None) -> int:
    body = {"title": "余额规则", "description": "余额不足时拒绝下单"}
    if model_id is not None:
        body["model_id"] = model_id
    response = client.post("/api/tasks", json=body)
    assert response.status_code == 200
    return response.json()["id"]


def _retrieve_hits(*_args, **_kwargs):
    return ProjectKnowledgeSearchResult(
        configured=True,
        empty_reason="none",
        message="",
        hits=[
            KnowledgeHit(
                source_id=1,
                source_name="外部库A",
                provider_type="llm_wiki_django",
                chunk_id=101,
                title="同名规则",
                file_path="raw/sources/a.docx",
                document_path="raw/sources/a.docx",
                heading_path="规则 > A",
                score=0.9,
                weighted_score=0.9,
                snippet="A 规则内容",
                evidence_snippet="A 规则内容",
            ),
            KnowledgeHit(
                source_id=1,
                source_name="外部库A",
                provider_type="llm_wiki_django",
                chunk_id=102,
                title="同名规则",
                file_path="raw/sources/b.docx",
                document_path="raw/sources/b.docx",
                heading_path="规则 > B",
                score=0.8,
                weighted_score=0.8,
                snippet="B 规则内容",
                evidence_snippet="B 规则内容",
            ),
        ],
        warnings=[],
    )


def _install_point_chat(monkeypatch, messages=None):
    payload = json.dumps(
        {
            "test_points": [
                {
                    "stable_key": "TP-001",
                    "title": "验证已确认引用",
                    "verification_goal": "验证确认后的需求行为",
                    "dimension": "positive",
                    "priority": "P1",
                    "citation_ids": [],
                }
            ]
        },
        ensure_ascii=False,
    )
    def chat(**kwargs):
        if messages is not None:
            messages.append(kwargs["messages"])
        return payload

    monkeypatch.setattr("app.api.tasks._TEST_POINTS_CHAT_FN", chat)
    monkeypatch.setattr("app.services.task_pipeline._TEST_POINTS_CHAT_FN", chat)


def _confirm(
    client: TestClient,
    task_id: int,
    selected: list[int],
    supplemental: str = "",
    monkeypatch=None,
    **extra,
):
    if monkeypatch is not None:
        _install_point_chat(monkeypatch)
    checkpoint = client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()
    payload = {
        "selected_citation_ids": selected,
        "supplemental_text": supplemental,
        "expected_version": checkpoint["version"],
        "idempotency_key": f"checkpoint-test-{task_id}",
    }
    payload.update(extra)
    response = client.post(f"/api/tasks/{task_id}/retrieval-checkpoint/confirm", json=payload)
    if response.status_code == 200:
        for _ in range(80):
            current = client.get(f"/api/tasks/{task_id}").json()
            if current["status"] == "awaiting_test_point_confirmation":
                point_checkpoint = client.get(f"/api/tasks/{task_id}/test-points").json()
                point_response = client.post(
                    f"/api/tasks/{task_id}/test-points/confirm",
                    json={
                        "points": point_checkpoint["points"],
                        "expected_version": point_checkpoint["version"],
                        "idempotency_key": f"checkpoint-points-{task_id}-{point_checkpoint['version']}",
                    },
                )
                assert point_response.status_code == 200
                continue
            if current["status"] not in {"generating", "retrieving", "generating_test_points"}:
                return type("Response", (), {"status_code": 200, "json": lambda self: current})()
            time.sleep(0.05)
    return response


def test_retrieval_stops_before_chat_and_get_restores_checkpoint(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    retrieve_calls = {"count": 0}
    chat_calls = {"count": 0}

    def retrieve(*args, **kwargs):
        retrieve_calls["count"] += 1
        return _retrieve_hits()

    def chat(**kwargs):
        chat_calls["count"] += 1
        return "# 用例\n生成完成"

    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", retrieve)
    monkeypatch.setattr("app.api.tasks._GENERATE_CHAT_FN", chat)
    monkeypatch.setattr("app.services.task_pipeline._GENERATE_CHAT_FN", chat)
    response = client.post(f"/api/tasks/{task_id}/generate")
    assert response.json()["status"] == "awaiting_confirmation"
    assert retrieve_calls["count"] == 1
    assert chat_calls["count"] == 0
    checkpoint = client.get(f"/api/tasks/{task_id}/retrieval-checkpoint")
    assert checkpoint.status_code == 200
    assert checkpoint.json()["status"] == "pending"
    assert len(checkpoint.json()["candidate_citations"]) == 2


def test_confirmation_exposes_full_frozen_evidence_instead_of_short_excerpt(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    task_id = _task(client, _model(client))
    full_text = "规则背景。" * 600 + "3.3.1 关键条款位于完整命中片段尾部。"

    def retrieve(*args, **kwargs):
        result = _retrieve_hits()
        result.hits[0].snippet = "规则背景摘要。"
        result.hits[0].evidence_snippet = full_text
        return result

    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", retrieve)
    assert client.post(f"/api/tasks/{task_id}/generate?wait=1").json()["status"] == "awaiting_confirmation"
    checkpoint = client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()
    citation = checkpoint["candidate_citations"][0]
    assert len(citation["snippet"]) < len(citation["content_excerpt"]) < len(full_text)
    assert citation["evidence_snippet"] == full_text
    assert citation["evidence_snippet"].endswith("3.3.1 关键条款位于完整命中片段尾部。")


def test_confirm_subset_and_supplemental_resumes_once_without_retrieve(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    calls = {"retrieve": 0, "chat": 0, "messages": []}
    point_messages = []
    _install_point_chat(monkeypatch, point_messages)

    def retrieve(*args, **kwargs):
        calls["retrieve"] += 1
        return _retrieve_hits()

    def chat(**kwargs):
        calls["chat"] += 1
        calls["messages"].append(kwargs["messages"])
        return "# 已确认用例\n生成完成"

    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", retrieve)
    monkeypatch.setattr("app.api.tasks._GENERATE_CHAT_FN", chat)
    monkeypatch.setattr("app.services.task_pipeline._GENERATE_CHAT_FN", chat)
    assert client.post(f"/api/tasks/{task_id}/generate").json()["status"] == "awaiting_confirmation"
    checkpoint = client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()
    second_id = checkpoint["candidate_citations"][1]["id"]
    response = _confirm(client, task_id, [second_id], "只关注 B 规则")
    assert response.status_code == 200
    assert response.json()["status"] == "generated", {
        "task": response.json(),
        "events": client.get(f"/api/tasks/{task_id}/events").json(),
    }
    assert calls["retrieve"] == 1
    assert calls["chat"] == 1
    joined = "\n".join(item["content"] for item in calls["messages"][0])
    assert "B 规则内容" in joined
    assert "A 规则内容" not in joined
    assert "只关注 B 规则" in joined
    point_input = "\n".join(item["content"] for item in point_messages[0])
    assert "B 规则内容" in point_input
    assert "A 规则内容" not in point_input
    assert "只关注 B 规则" in point_input

    # Downstream displays use only selected citations; the candidate snapshot
    # remains intact for audit and historical checkpoint inspection.
    assert [item["id"] for item in client.get(f"/api/tasks/{task_id}/citations").json()] == [second_id]
    assert client.get(f"/api/tasks/{task_id}").json()["citation_count"] == 1
    assert next(item for item in client.get("/api/tasks").json() if item["id"] == task_id)["citation_count"] == 1
    assert len(client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()["candidate_citations"]) == 2
    assert [item["citation_id"] for item in client.get(f"/api/tasks/{task_id}/coverage").json()["citations"]] == [second_id]

    # Even stale point links must not expose deselected evidence in coverage
    # or in a subsequent point-by-point generation attempt.
    first_id = checkpoint["candidate_citations"][0]["id"]
    with Session(get_engine()) as session:
        point = session.exec(select(PointRow).where(PointRow.task_id == task_id)).first()
        session.add(PointCitationRow(test_point_id=point.id, citation_id=first_id))
        session.add(PointCitationRow(test_point_id=point.id, citation_id=second_id))
        session.commit()
        evidence = _citations_for_point(session, task_id, point)
        assert "B 规则内容" in evidence
        assert "A 规则内容" not in evidence
        with pytest.raises(ValueError, match="未在检索确认中选用"):
            validate_point_inputs(session, session.get(GenerationTask, task_id), [{
                "stable_key": "TP-001", "title": "不能重新选入已排除引用", "verification_goal": "验证引用范围",
                "dimension": "positive", "priority": "P1", "citation_ids": [first_id],
            }])
        assert len(session.exec(select(TaskCitation).where(TaskCitation.task_id == task_id)).all()) == 2
    coverage = client.get(f"/api/tasks/{task_id}/coverage").json()
    assert coverage["points"][0]["citation_ids"] == [second_id]


def test_citation_selection_handles_empty_selection_and_new_attempt(tmp_app_data):
    client = TestClient(create_app())
    task_id = _task(client)
    with Session(get_engine()) as session:
        rows = [TaskCitation(task_id=task_id, citation_type="external", title=title, path=title) for title in ["A", "B"]]
        session.add_all(rows)
        session.commit()
        ids = [row.id for row in rows]
        # Legacy tasks with no checkpoint keep their saved references.
        assert [row.id for row in effective_task_citations(session, task_id)] == ids
        checkpoint = TaskRetrievalCheckpoint(
            task_id=task_id, attempt=1, status="confirmed",
            candidate_citation_ids_json=json.dumps(ids), selected_citation_ids_json="[]",
        )
        session.add(checkpoint)
        session.commit()
        assert effective_task_citations(session, task_id) == []
        assert effective_citation_counts(session, [task_id]).get(task_id, 0) == 0
        assert client.get(f"/api/tasks/{task_id}/citations").json() == []
        assert client.get(f"/api/tasks/{task_id}").json()["citation_count"] == 0

        # A new pending retrieval presents its candidates, rather than reusing
        # the previous attempt's empty confirmed selection.
        latest = TaskRetrievalCheckpoint(task_id=task_id, attempt=2, status="pending")
        session.add(latest)
        session.commit()
        assert [row.id for row in effective_task_citations(session, task_id)] == ids
        assert effective_citation_counts(session, [task_id]) == {task_id: 2}
        latest.status = "confirmed"
        latest.selected_citation_ids_json = json.dumps([ids[1]])
        session.add(latest)
        session.commit()
        assert [row.id for row in effective_task_citations(session, task_id)] == [ids[1]]
        assert effective_citation_counts(session, [task_id]) == {task_id: 1}


def test_duplicate_titles_use_distinct_citation_identity(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    messages: list[str] = []

    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", lambda *a, **k: _retrieve_hits())
    monkeypatch.setattr(
        "app.api.tasks._GENERATE_CHAT_FN",
        lambda **kwargs: messages.append("\n".join(x["content"] for x in kwargs["messages"])) or "# 完成",
    )
    monkeypatch.setattr(
        "app.services.task_pipeline._GENERATE_CHAT_FN",
        lambda **kwargs: messages.append("\n".join(x["content"] for x in kwargs["messages"])) or "# 完成",
    )
    client.post(f"/api/tasks/{task_id}/generate")
    cp = client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()
    _confirm(client, task_id, [cp["candidate_citations"][1]["id"]], monkeypatch=monkeypatch)
    assert "B 规则内容" in messages[0]
    assert "A 规则内容" not in messages[0]


def test_checkpoint_validation_idempotency_and_cross_task(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    model_id = _model(client)
    first = _task(client, model_id)
    second = _task(client, model_id)
    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", lambda *a, **k: _retrieve_hits())
    monkeypatch.setattr("app.api.tasks._GENERATE_CHAT_FN", lambda **kwargs: "# 完成")
    client.post(f"/api/tasks/{first}/generate")
    client.post(f"/api/tasks/{second}/generate")
    first_cp = client.get(f"/api/tasks/{first}/retrieval-checkpoint").json()
    second_cp = client.get(f"/api/tasks/{second}/retrieval-checkpoint").json()
    empty = _confirm(client, first, [], monkeypatch=monkeypatch)
    assert empty.status_code == 422
    cross = _confirm(client, first, [second_cp["candidate_citations"][0]["id"]], monkeypatch=monkeypatch)
    assert cross.status_code == 422
    stale = _confirm(client, first, [first_cp["candidate_citations"][0]["id"]], monkeypatch=monkeypatch, expected_version=999)
    assert stale.status_code == 409
    confirmed = _confirm(client, first, [first_cp["candidate_citations"][0]["id"]], monkeypatch=monkeypatch)
    assert confirmed.status_code == 200
    repeated = client.post(
        f"/api/tasks/{first}/retrieval-checkpoint/confirm",
        json={
            "selected_citation_ids": [first_cp["candidate_citations"][0]["id"]],
            "supplemental_text": "",
            "expected_version": first_cp["version"],
            "idempotency_key": f"checkpoint-test-{first}",
        },
    )
    assert repeated.status_code == 200


def test_no_model_fails_before_retrieval_or_checkpoint(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    task_id = _task(client)
    called = {"retrieve": False}
    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", lambda *a, **k: called.__setitem__("retrieve", True))
    response = client.post(f"/api/tasks/{task_id}/generate")
    assert response.json()["status"] == "failed"
    assert called["retrieve"] is False
    assert client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").status_code == 404


def test_auto_review_is_persisted_on_pending_checkpoint(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", lambda *a, **k: _retrieve_hits())
    monkeypatch.setattr("app.api.tasks._GENERATE_CHAT_FN", lambda **kwargs: "# 完成")
    response = client.post(f"/api/tasks/{task_id}/generate?auto_review=true")
    assert response.json()["status"] == "awaiting_confirmation"
    with Session(get_engine()) as session:
        checkpoint = session.get(TaskRetrievalCheckpoint, client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()["id"])
        assert checkpoint is not None
        assert checkpoint.auto_review is True


def test_concurrent_confirm_schedules_one_job(tmp_app_data, monkeypatch):
    import app.api.tasks as tasks_api
    from app.schemas.tasks import RetrievalCheckpointConfirm

    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    monkeypatch.setattr("app.services.task_pipeline.search_project_knowledge", lambda *a, **k: _retrieve_hits())
    monkeypatch.setattr("app.api.tasks._GENERATE_CHAT_FN", lambda **kwargs: "# 完成")
    monkeypatch.setattr("app.services.task_pipeline._GENERATE_CHAT_FN", lambda **kwargs: "# 完成")
    assert client.post(f"/api/tasks/{task_id}/generate").json()["status"] == "awaiting_confirmation"
    checkpoint = client.get(f"/api/tasks/{task_id}/retrieval-checkpoint").json()
    body = RetrievalCheckpointConfirm(
        selected_citation_ids=[checkpoint["candidate_citations"][0]["id"]],
        supplemental_text="",
        expected_version=checkpoint["version"],
        idempotency_key="concurrent-confirm",
    )
    scheduled: list[int] = []
    errors: list[BaseException] = []

    def invoke() -> None:
        try:
            background = BackgroundTasks()
            with Session(get_engine()) as session:
                tasks_api.confirm_retrieval_checkpoint(task_id, body, background, session)
            scheduled.append(len(background.tasks))
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=invoke) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert errors == []
    assert sorted(scheduled) == [0, 1]


def test_startup_recovery_only_schedules_confirmed_without_draft(tmp_app_data, monkeypatch):
    import app.services.task_jobs as task_jobs

    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, task_id)
        assert task is not None
        task.status = "generating"
        checkpoint = TaskRetrievalCheckpoint(
            task_id=task_id,
            attempt=1,
            status="confirmed",
            selected_citation_ids_json="[]",
            candidate_citation_ids_json="[]",
            retrieval_json=json.dumps({"context": {}}),
        )
        session.add(checkpoint)
        session.commit()

    started: list[tuple[int, bool]] = []

    class FakeThread:
        def __init__(self, *, target, args, daemon):
            self.args = args

        def start(self):
            started.append((int(self.args[0]), bool(self.args[1])))

    monkeypatch.setattr(task_jobs.threading, "Thread", FakeThread)
    assert task_jobs.recover_generation_jobs() == [task_id]
    assert started == [(task_id, False)]
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, task_id)
        assert task is not None
        session.add(CaseDraft(task_id=task_id, version=1, content_md="# existing"))
        session.commit()
    started.clear()
    assert task_jobs.recover_generation_jobs() == []
    assert started == []


def test_recovery_uses_latest_checkpoint_before_lease_eligibility(tmp_app_data, monkeypatch):
    import app.services.task_jobs as task_jobs
    from datetime import datetime, timedelta

    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, task_id)
        assert task is not None
        task.status = "generating"
        old = TaskRetrievalCheckpoint(
            task_id=task_id, attempt=1, status="confirmed",
            resume_claim_token="old-token", resume_claimed_at=datetime.now() - timedelta(minutes=10),
        )
        latest = TaskRetrievalCheckpoint(
            task_id=task_id, attempt=2, status="confirmed",
            resume_claim_token="current-token", resume_claimed_at=datetime.now(),
        )
        session.add(old)
        session.add(latest)
        session.commit()
    started: list[tuple] = []

    class FakeThread:
        def __init__(self, **kwargs):
            self.args = kwargs["args"]

        def start(self):
            started.append(self.args)

    monkeypatch.setattr(task_jobs.threading, "Thread", FakeThread)
    assert task_jobs.recover_generation_jobs() == []
    assert started == []


def test_heartbeat_keeps_running_lease_and_old_finish_cannot_overwrite_new_owner(tmp_app_data):
    import app.services.task_jobs as task_jobs
    from datetime import datetime, timedelta
    from threading import Event

    client = TestClient(create_app())
    model_id = _model(client)
    task_id = _task(client, model_id)
    with Session(get_engine()) as session:
        checkpoint = TaskRetrievalCheckpoint(
            task_id=task_id, attempt=1, status="confirmed", resume_claim_token="token-a",
            resume_claimed_at=task_jobs._utcnow() - timedelta(minutes=10), resume_status="running",
        )
        session.add(checkpoint)
        session.commit()
        checkpoint_id = int(checkpoint.id)
        original = checkpoint.resume_claimed_at
    class OneTick:
        def __init__(self):
            self.calls = 0

        def wait(self, _interval):
            self.calls += 1
            return self.calls > 1

    tick = OneTick()
    task_jobs._heartbeat_resume_claim(checkpoint_id, "token-a", tick, interval=0)
    with Session(get_engine()) as session:
        checkpoint = session.get(TaskRetrievalCheckpoint, checkpoint_id)
        assert checkpoint is not None
        assert checkpoint.resume_claimed_at > original
        checkpoint.resume_claim_token = "token-b"
        checkpoint.resume_status = "running"
        session.add(checkpoint)
        session.commit()
    task_jobs._finish_resume_claim(
        task_jobs._JobClaim(True, checkpoint_id=checkpoint_id, claim_token="token-a"),
        "failed",
    )
    with Session(get_engine()) as session:
        checkpoint = session.get(TaskRetrievalCheckpoint, checkpoint_id)
        assert checkpoint is not None
        assert checkpoint.resume_claim_token == "token-b"
        assert checkpoint.resume_status == "running"


def test_unconfigured_and_no_hits_external_knowledge_allow_empty_context_confirm(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    model_id = _model(client)
    monkeypatch.setattr("app.api.tasks._GENERATE_CHAT_FN", lambda **kwargs: "# 用例\n生成完成")
    monkeypatch.setattr("app.services.task_pipeline._GENERATE_CHAT_FN", lambda **kwargs: "# 用例\n生成完成")

    # 1. Project has no external knowledge source configured -> not_configured
    task1 = _task(client, model_id)
    res1 = client.post(f"/api/tasks/{task1}/generate")
    assert res1.status_code == 200
    assert res1.json()["status"] == "awaiting_confirmation"
    cp1 = client.get(f"/api/tasks/{task1}/retrieval-checkpoint").json()
    assert cp1["knowledge_status"] == "not_configured"
    assert cp1["knowledge_message"] == "该项目未配置知识库，可联系管理员添加"
    assert cp1["candidate_citations"] == []

    # Without allow_empty_context and without supplemental_text -> 422
    blocked = _confirm(client, task1, [], monkeypatch=monkeypatch)
    assert blocked.status_code == 422

    # With allow_empty_context=True -> confirms and generates test points & draft
    confirmed1 = _confirm(client, task1, [], monkeypatch=monkeypatch, allow_empty_context=True)
    assert confirmed1.status_code == 200
    assert confirmed1.json()["status"] == "generated"

    # 2. Project has external source configured but search returns 0 hits -> no_hits
    monkeypatch.setattr(
        "app.services.task_pipeline.search_project_knowledge",
        lambda *_a, **_k: ProjectKnowledgeSearchResult(
            configured=True,
            empty_reason="no_hits",
            message="未检索到相关内容",
            hits=[],
            warnings=[],
        ),
    )
    task2 = _task(client, model_id)
    res2 = client.post(f"/api/tasks/{task2}/generate")
    assert res2.status_code == 200
    cp2 = client.get(f"/api/tasks/{task2}/retrieval-checkpoint").json()
    assert cp2["knowledge_status"] == "no_hits"
    assert cp2["knowledge_message"] == "未检索到相关内容"
    assert cp2["candidate_citations"] == []

    confirmed2 = _confirm(client, task2, [], monkeypatch=monkeypatch, allow_empty_context=True)
    assert confirmed2.status_code == 200
    assert confirmed2.json()["status"] == "generated"
