"""Unit tests for DSH autonomous retrieval agent, Tool Ledger grounding, fallback and lifecycle."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db
from app.main import create_app
from app.models.entities import (
    GenerationTask,
    Project,
    Requirement,
    TaskCitation,
    TaskEvent,
    TaskRetrievalCheckpoint,
    TaskRetrievalRun,
)
from app.models.external_wiki import ProjectKnowledgeSource
from app.services import agent_gateway, retrieval_agent, task_jobs
from app.services.knowledge_providers.base import KnowledgeHit, ProjectKnowledgeSearchResult
from app.services.pipeline.retrieval import run_retrieval_stage
from app.services.task_stream import task_stream

ALLOWED_PROJECT_ID = "01a9c36b-492e-4906-81a6-b54f917a2455"
FOREIGN_PROJECT_ID = "99999999-492e-4906-81a6-b54f917a2455"
WEKNORA_DOCUMENT_ID = "33333333-3333-4333-8333-333333333333"
WEKNORA_CHUNK_ID = "44444444-4444-4444-8444-444444444444"


def _sse_frame(event: str, payload: object) -> str:
    data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return f"event: {event}\ndata: {data}\n\n"


@pytest.fixture
def retrieval_env(tmp_app_data, monkeypatch):
    init_db()
    monkeypatch.setattr(config, "RETRIEVAL_EXECUTOR", "dsh")
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_PRESET", "casegen-retrieval")
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_MODEL", "")
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_TIMEOUT_SEC", 60)
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_MAX_TOOL_CALLS", 12)
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_MAX_CITATIONS", 15)
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_FALLBACK_TO_STANDARD", False)
    monkeypatch.setattr(config, "WIKI_MCP_URL", "")
    monkeypatch.setattr(config, "WIKI_MCP_TOKEN", "")
    monkeypatch.setattr(config, "AGENT_ENABLED", True)
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    agent_gateway.auth_circuit.reset()

    with Session(get_engine()) as session:
        project = Project(name="竞价测试项目", slug="bidding-eval-test", is_public=True)
        session.add(project)
        session.flush()
        source = ProjectKnowledgeSource(
            project_id=project.id,
            name="竞价规则库",
            provider_type="llm_wiki_django",
            base_url="http://127.0.0.1:8091",
            config_json=json.dumps(
                {
                    "external_project_id": ALLOWED_PROJECT_ID,
                    "external_project_name": "竞价交易规则评测",
                    "top_k": 6,
                },
                ensure_ascii=False,
            ),
            weight=1.0,
            enabled=True,
        )
        session.add(source)
        req = Requirement(
            project_id=project.id,
            title="收盘价计算规则",
            description="覆盖有成交、无成交、停牌及集合竞价收盘价规则",
            focus_tags_json=json.dumps(["收盘价", "无成交"], ensure_ascii=False),
        )
        session.add(req)
        session.flush()
        task = GenerationTask(
            requirement_id=req.id,
            project_id=project.id,
            status="retrieving",
            generation_granularity="detailed",
        )
        session.add(task)
        session.commit()
        ids = {
            "project_id": int(project.id),
            "source_id": int(source.id),
            "requirement_id": int(req.id),
            "task_id": int(task.id),
        }

    yield ids
    agent_gateway.set_default_transport(None)
    agent_gateway.auth_circuit.reset()


def _install_mock_dsh(
    monkeypatch,
    *,
    sse_frames: list[str] | None = None,
    presets: list[dict] | None = None,
    reasoning_effort: str | None = None,
    scoped_records: list[dict] | None = None,
):
    state: dict = {
        "calls": [],
        "workspace": None,
        "session_body": None,
        "prompt_body": None,
        "cancels": 0,
        "deleted_sessions": [],
        "deleted_workspaces": [],
    }

    def ok(data):
        return httpx.Response(200, json={"ok": True, "data": data})

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        state["calls"].append((request.method, path))
        if path.endswith("/models"):
            default = {"provider": "magpie", "model": "group/deepseek-flash"}
            model_row = {"provider": "magpie", "id": "group/deepseek-flash"}
            if reasoning_effort is not None:
                default["reasoningEffort"] = reasoning_effort
                model_row["reasoning"] = {"efforts": [{"id": "off"}, {"id": "high"}]}
            return ok({"defaultModel": default, "models": [model_row]})
        if path.endswith("/presets"):
            return ok({"presets": presets if presets is not None else [{"id": "casegen-retrieval"}]})
        if path.endswith("/workspaces") and request.method == "POST":
            state["workspace"] = Path(json.loads(request.content)["path"])
            return ok({"id": "ws-ret-1"})
        if path.endswith("/sessions") and request.method == "POST":
            body = json.loads(request.content)
            state["session_body"] = body
            return ok({"sessionId": "sess-ret-1"})
        if path.endswith("/permission") and request.method == "PUT":
            return ok({})
        if path.endswith("/sessions/sess-ret-1") and request.method == "GET":
            model_info = {"provider": "magpie", "model": "group/deepseek-flash"}
            if reasoning_effort is not None:
                model_info["reasoningEffort"] = reasoning_effort
            return ok(
                {
                    "cwd": str(state["workspace"]),
                    "agentPreset": "casegen-retrieval",
                    "model": model_info,
                }
            )
        if path.endswith("/prompt-stream") and request.method == "POST":
            state["prompt_body"] = json.loads(request.content)
            if scoped_records is not None:
                from app.services.retrieval_scope import LEDGER_FILE, SCOPE_FILE
                scope = json.loads((state["workspace"] / SCOPE_FILE).read_text())
                (state["workspace"] / LEDGER_FILE).write_text(json.dumps({
                    "version": 1, "run_id": scope["run_id"], "records": scoped_records,
                }))
            body = "".join(sse_frames or [])
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=body.encode("utf-8"),
            )
        if path.endswith("/cancel") and request.method == "POST":
            state["cancels"] += 1
            return ok({})
        if request.method == "DELETE" and "/sessions/" in path:
            state["deleted_sessions"].append(path.rsplit("/", 1)[-1])
            return ok({})
        if request.method == "DELETE" and "/workspaces/" in path:
            state["deleted_workspaces"].append(path.rsplit("/", 1)[-1])
            return ok({})
        return httpx.Response(404, json={"ok": False})

    transport = httpx.MockTransport(handler)
    agent_gateway.set_default_transport(transport)
    return state


def test_task_retrieval_run_active_unique_index(retrieval_env):
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        assert task is not None
        r1 = TaskRetrievalRun(
            task_id=task.id, task_created_at=task.created_at, status="running"
        )
        r2 = TaskRetrievalRun(
            task_id=task.id, task_created_at=task.created_at, status="preparing"
        )
        session.add(r1)
        session.commit()
        session.add(r2)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_dsh_agent_retrieval_happy_path_grounds_section_and_snippet(retrieval_env, monkeypatch):
    search_1_result = {
        "projectId": ALLOWED_PROJECT_ID,
        "query": "收盘价 集合竞价 规则",
        "results": [
            {
                "path": "上交所交易规则.docx",
                "title": "收盘价计算",
                "snippet": "收盘价通过收盘集合竞价产生……（截断）",
                "chunkId": 101,
                "headingPath": "第四章 > 4.1.3 收盘价",
                "pageNo": 18,
                "score": 0.91,
            },
            {
                "path": "上交所交易规则.docx",
                "title": "开盘价计算",
                "snippet": "开盘价通过开盘集合竞价产生。",
                "chunkId": 999,
                "headingPath": "第四章 > 4.1.2 开盘价",
                "pageNo": 17,
                "score": 0.85,
            },
        ],
    }
    search_2_result = {
        "projectId": ALLOWED_PROJECT_ID,
        "query": "收盘价 无成交 前收盘价",
        "results": [
            {
                "path": "竞价交易系统需求说明（补充）.md",
                "title": "收盘价无成交补充",
                "snippet": "当日无成交的，以前收盘价为当日收盘价。",
                "chunkId": 202,
                "headingPath": "4 收盘价 > 4.2 无成交处理",
                "pageNo": None,
                "score": 0.88,
            }
        ],
    }
    part_1_text = "第4.1.3条 收盘价为当日该证券最后一笔交易前一分钟所有交易的成交量加权平均价。"
    part_2_text = "收盘集合竞价不能产生收盘价的，以最后一笔成交前一分钟加权平均价为准。"
    section_part_1 = {
        "projectId": ALLOWED_PROJECT_ID,
        "chunkId": 101,
        "path": "上交所交易规则.docx",
        "title": "收盘价计算",
        "headingPath": "第四章 > 4.1.3 收盘价",
        "sectionId": 5001,
        "content": part_1_text,
        "offset": 0,
        "totalChars": len(part_1_text) + len(part_2_text),
        "nextOffset": len(part_1_text),
        "complete": False,
    }
    section_part_2 = {
        "projectId": ALLOWED_PROJECT_ID,
        "chunkId": 101,
        "path": "上交所交易规则.docx",
        "title": "收盘价计算",
        "headingPath": "第四章 > 4.1.3 收盘价",
        "sectionId": 5001,
        "content": part_2_text,
        "offset": len(part_1_text),
        "totalChars": len(part_1_text) + len(part_2_text),
        "nextOffset": None,
        "complete": True,
    }
    final_json = {
        "schema_version": "retrieval-result.v1",
        "status": "ready",
        "search_plan": ["查询主规则收盘价计算", "补查无成交与停牌兜底规则"],
        "hits": [
            {
                "external_project_id": ALLOWED_PROJECT_ID,
                "chunk_id": 101,
                "document_path": "Agent写错的路径应被账本覆盖.docx",
                "title": "Agent写错的标题",
                "heading_path": "错误章节",
                "evidence_mode": "section",
                "relevance": "high",
                "reason": "覆盖收盘集合竞价和加权平均价主规则",
            },
            {
                "external_project_id": ALLOWED_PROJECT_ID,
                "chunk_id": 202,
                "document_path": "竞价交易系统需求说明（补充）.md",
                "title": "收盘价无成交补充",
                "heading_path": "4 收盘价 > 4.2 无成交处理",
                "evidence_mode": "snippet",
                "relevance": "high",
                "reason": "覆盖当日无成交取前收盘价",
            },
            # Forged chunk_id not in ToolLedger -> must be silently dropped.
            {
                "external_project_id": ALLOWED_PROJECT_ID,
                "chunk_id": 77777,
                "document_path": "forged.md",
                "title": "伪造证据",
                "heading_path": "",
                "evidence_mode": "snippet",
                "relevance": "high",
                "reason": "伪造",
            },
            # Unauthorized foreign project -> must be dropped.
            {
                "external_project_id": FOREIGN_PROJECT_ID,
                "chunk_id": 101,
                "document_path": "secret.md",
                "title": "越权证据",
                "heading_path": "",
                "evidence_mode": "snippet",
                "relevance": "high",
                "reason": "越权",
            },
        ],
        "dropped_noise": [
            {"chunk_id": 999, "title": "开盘价计算", "reason": "跨模块噪音（属于开盘价）"}
        ],
        "knowledge_gaps": ["未检索到熔断期间收盘价的专门条款"],
    }

    frames = [
        _sse_frame("connected", {"sessionId": "sess-ret-1"}),
        _sse_frame("delta", {"delta": "我将先拆解收盘价子查询…"}),
        _sse_frame(
            "tool_call",
            {
                "id": "call-1",
                "name": "mcp__casegen_wiki__wiki_search",
                "arguments": {"projectId": ALLOWED_PROJECT_ID, "query": "收盘价 集合竞价 规则"},
            },
        ),
        _sse_frame("tool_result", {"id": "call-1", "result": json.dumps(search_1_result, ensure_ascii=False)}),
        _sse_frame(
            "tool_call",
            {
                "id": "call-2",
                "name": "mcp__casegen_wiki__wiki_read_evidence",
                "arguments": {"projectId": ALLOWED_PROJECT_ID, "chunkId": 101, "offset": 0},
            },
        ),
        _sse_frame("tool_result", {"id": "call-2", "result": json.dumps(section_part_1, ensure_ascii=False)}),
        _sse_frame(
            "tool_call",
            {
                "id": "call-3",
                "name": "mcp__casegen_wiki__wiki_read_evidence",
                "arguments": {"projectId": ALLOWED_PROJECT_ID, "chunkId": 101, "offset": len(part_1_text)},
            },
        ),
        _sse_frame("tool_result", {"id": "call-3", "result": json.dumps(section_part_2, ensure_ascii=False)}),
        _sse_frame(
            "tool_call",
            {
                "id": "call-4",
                "name": "mcp__casegen_wiki__wiki_search",
                "arguments": {"projectId": ALLOWED_PROJECT_ID, "query": "收盘价 无成交 前收盘价"},
            },
        ),
        _sse_frame("tool_result", {"id": "call-4", "result": json.dumps(search_2_result, ensure_ascii=False)}),
        _sse_frame("delta", {"delta": "```json\n" + json.dumps(final_json, ensure_ascii=False) + "\n```"}),
        _sse_frame("usage", {"usage": {"inputTokens": 300, "outputTokens": 120, "totalTokens": 420}}),
        _sse_frame("turn_end", {"reason": "completed"}),
        _sse_frame("done", "[DONE]"),
    ]
    state = _install_mock_dsh(monkeypatch, sse_frames=frames, reasoning_effort="high")

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        result_task = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert result_task.status == "awaiting_confirmation"
        assert state["session_body"]["reasoningEffort"] == "high"

        citations = session.exec(
            select(TaskCitation).where(TaskCitation.task_id == task.id).order_by(TaskCitation.id.asc())
        ).all()
        # Only chunk 101 and 202 survive grounding; 77777 (forged) & foreign project are dropped.
        assert len(citations) == 2
        by_title = {c.title: c for c in citations}
        assert "收盘价计算" in by_title
        assert "收盘价无成交补充" in by_title
        # Section content was merged from both paginated wiki_read_evidence slices.
        c101 = by_title["收盘价计算"]
        assert c101.path == "上交所交易规则.docx"
        assert c101.heading_path == "第四章 > 4.1.3 收盘价"
        assert "成交量加权平均价" in c101.content_excerpt
        assert "收盘集合竞价不能产生收盘价的" in c101.content_excerpt
        meta_101 = json.loads(c101.external_metadata_json or "{}")
        assert meta_101["evidence_mode"] == "section"
        assert meta_101["relevance"] == "high"
        assert meta_101["reason"] == "覆盖收盘集合竞价和加权平均价主规则"

        cp = session.exec(
            select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)
        ).first()
        assert cp is not None
        snap = json.loads(cp.retrieval_json)
        assert snap["knowledge_status"] == "ready"
        agent_meta = snap["agent_retrieval"]
        assert agent_meta["verified_hit_count"] == 2
        assert agent_meta["dropped_unverified_count"] == 1
        assert agent_meta["dropped_unauthorized_count"] == 1
        assert agent_meta["ledger"]["search_calls_count"] == 2
        assert agent_meta["ledger"]["read_calls_count"] == 2
        assert agent_meta["dropped_noise"][0]["chunk_id"] == 999
        assert agent_meta["knowledge_gaps"] == ["未检索到熔断期间收盘价的专门条款"]

        run = session.exec(
            select(TaskRetrievalRun).where(TaskRetrievalRun.task_id == task.id)
        ).first()
        assert run is not None
        assert run.status == "succeeded"
        assert run.checkpoint_id == cp.id


def test_dsh_agent_ready_with_only_forged_hits_fails_cleanly(retrieval_env, monkeypatch):
    final_json = {
        "schema_version": "retrieval-result.v1",
        "status": "ready",
        "search_plan": ["查询收盘价"],
        "hits": [
            {
                "external_project_id": ALLOWED_PROJECT_ID,
                "chunk_id": 88888,
                "document_path": "fake.md",
                "title": "完全捏造",
                "heading_path": "",
                "evidence_mode": "snippet",
                "relevance": "high",
                "reason": "捏造",
            }
        ],
        "dropped_noise": [],
        "knowledge_gaps": [],
    }
    frames = [
        _sse_frame("connected", {"sessionId": "sess-ret-1"}),
        _sse_frame("delta", {"delta": json.dumps(final_json, ensure_ascii=False)}),
        _sse_frame("turn_end", {"reason": "completed"}),
        _sse_frame("done", "[DONE]"),
    ]
    _install_mock_dsh(monkeypatch, sse_frames=frames)

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        result_task = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert result_task.status == "failed"
        assert "no_verified_hits" in (result_task.error_message or "")
        assert session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all() == []
        run = session.exec(select(TaskRetrievalRun).where(TaskRetrievalRun.task_id == task.id)).first()
        assert run is not None and run.status == "failed" and run.error_category == "no_verified_hits"


def test_dsh_agent_no_hits_enters_awaiting_confirmation(retrieval_env, monkeypatch):
    final_json = {
        "schema_version": "retrieval-result.v1",
        "status": "no_hits",
        "search_plan": ["尝试检索期权行权规则"],
        "hits": [],
        "dropped_noise": [],
        "knowledge_gaps": ["知识库不含期权相关规则"],
    }
    frames = [
        _sse_frame("connected", {"sessionId": "sess-ret-1"}),
        _sse_frame("delta", {"delta": json.dumps(final_json, ensure_ascii=False)}),
        _sse_frame("turn_end", {"reason": "completed"}),
        _sse_frame("done", "[DONE]"),
    ]
    _install_mock_dsh(monkeypatch, sse_frames=frames)

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        result_task = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert result_task.status == "awaiting_confirmation"
        cp = session.exec(
            select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)
        ).first()
        assert cp is not None
        snap = json.loads(cp.retrieval_json)
        assert snap["knowledge_status"] == "no_hits"
        assert snap["agent_retrieval"]["knowledge_gaps"] == ["知识库不含期权相关规则"]


def test_dsh_agent_fallback_to_standard_when_enabled(retrieval_env, monkeypatch):
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_FALLBACK_TO_STANDARD", True)
    # Missing casegen-retrieval preset triggers preset_configuration error -> fallback.
    _install_mock_dsh(monkeypatch, presets=[{"id": "ptc"}])

    def fake_standard_search(session, project_id, query, top_k=None):
        return ProjectKnowledgeSearchResult(
            configured=True,
            empty_reason="none",
            hits=[
                KnowledgeHit(
                    source_id=retrieval_env["source_id"],
                    source_name="竞价规则库",
                    provider_type="llm_wiki_django",
                    chunk_id=303,
                    title="兜底标准检索片段",
                    document_path="fallback.md",
                    file_path="fallback.md",
                    snippet="标准单轮检索返回内容",
                    evidence_snippet="标准单轮检索返回内容",
                    score=0.77,
                    weighted_score=0.77,
                )
            ],
        )

    from app.services import task_pipeline

    monkeypatch.setattr(task_pipeline, "search_project_knowledge", fake_standard_search)

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        result_task = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert result_task.status == "awaiting_confirmation"
        citations = session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()
        assert len(citations) == 1 and citations[0].title == "兜底标准检索片段"
        events = session.exec(select(TaskEvent).where(TaskEvent.task_id == task.id)).all()
        assert any("自动回退标准单轮检索" in e.message for e in events)


def test_standard_executor_bypasses_dsh_completely(retrieval_env, monkeypatch):
    monkeypatch.setattr(config, "RETRIEVAL_EXECUTOR", "standard")
    state = _install_mock_dsh(monkeypatch)

    def fake_standard_search(session, project_id, query, top_k=None):
        return ProjectKnowledgeSearchResult(
            configured=True,
            empty_reason="none",
            hits=[
                KnowledgeHit(
                    source_id=retrieval_env["source_id"],
                    source_name="竞价规则库",
                    provider_type="llm_wiki_django",
                    chunk_id=404,
                    title="标准模式证据",
                    document_path="std.md",
                    file_path="std.md",
                    snippet="标准模式正文",
                    evidence_snippet="标准模式正文",
                    score=0.9,
                    weighted_score=0.9,
                )
            ],
        )

    from app.services import task_pipeline

    monkeypatch.setattr(task_pipeline, "search_project_knowledge", fake_standard_search)

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        result_task = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert result_task.status == "awaiting_confirmation"
        assert state["calls"] == []
        assert session.exec(select(TaskRetrievalRun)).all() == []


def test_direct_mcp_verification_grounds_unseen_chunk(monkeypatch):
    monkeypatch.setattr(config, "WIKI_MCP_URL", "http://127.0.0.1:8091/api/mcp/")
    monkeypatch.setattr(config, "WIKI_MCP_TOKEN", "secret-test-token")

    def mcp_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer secret-test-token"
        assert request.headers["MCP-Protocol-Version"] == "2025-03-26"
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": "verify-505",
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "projectId": ALLOWED_PROJECT_ID,
                                    "chunkId": 505,
                                    "path": "补充说明.md",
                                    "title": "撤单规则",
                                    "headingPath": "5 撤单",
                                    "sectionId": 88,
                                    "content": "已生效的撤单订单不允许再次撤销。",
                                    "offset": 0,
                                    "totalChars": 16,
                                    "complete": True,
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ]
                },
            },
        )

    src = retrieval_agent.AllowedWikiSource(
        source_id=3,
        source_name="竞价规则库",
        provider_type="llm_wiki_django",
        external_project_id=ALLOWED_PROJECT_ID,
        external_project_name="竞价",
        weight=1.0,
    )
    raw = json.dumps(
        {
            "schema_version": "retrieval-result.v1",
            "status": "ready",
            "search_plan": ["核验撤单"],
            "hits": [
                {
                    "external_project_id": ALLOWED_PROJECT_ID,
                    "chunk_id": 505,
                    "document_path": "补充说明.md",
                    "title": "撤单规则",
                    "heading_path": "5 撤单",
                    "evidence_mode": "section",
                    "relevance": "high",
                    "reason": "撤单不可再撤",
                }
            ],
            "dropped_noise": [],
            "knowledge_gaps": [],
        },
        ensure_ascii=False,
    )
    res, audit = retrieval_agent.parse_and_validate_retrieval_payload(
        raw,
        allowed_source_map={ALLOWED_PROJECT_ID: src},
        ledger=retrieval_agent.ToolLedger(),
        max_citations=10,
        verify_via_mcp=True,
        mcp_transport=httpx.MockTransport(mcp_handler),
    )
    assert res.empty_reason == "none"
    assert len(res.hits) == 1
    assert res.hits[0].evidence_snippet == "已生效的撤单订单不允许再次撤销。"
    assert audit["verified_hit_count"] == 1


def test_stop_retrieving_task_cancels_run_and_delete_cleans_up(retrieval_env, monkeypatch):
    state = _install_mock_dsh(monkeypatch)
    ws_dir = Path(config.agent_workspace_root()).resolve() / "retrievals" / "run-stop-test"
    ws_dir.mkdir(parents=True, exist_ok=True)
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        assert task is not None
        task.status = "retrieving"
        session.add(task)
        run = TaskRetrievalRun(
            id="run-stop-test",
            task_id=task.id,
            task_created_at=task.created_at,
            status="running",
            dsh_session_id="sess-ret-1",
            dsh_workspace_id="ws-ret-1",
            workspace_dir=str(ws_dir),
        )
        session.add(run)
        session.commit()

    with retrieval_agent._live_lock:
        retrieval_agent._live_runs.add("run-stop-test")
    try:
        with TestClient(create_app()) as client:
            resp = client.post(f"/api/tasks/{retrieval_env['task_id']}/stop")
            assert resp.status_code == 200
            assert resp.json()["status"] == "failed"

            with Session(get_engine()) as session:
                run_after = session.get(TaskRetrievalRun, "run-stop-test")
                assert run_after is not None
                assert run_after.status == "cancelled"
                assert run_after.error_category == "cancelled"

            del_resp = client.delete(f"/api/tasks/{retrieval_env['task_id']}")
            assert del_resp.status_code == 200
    finally:
        with retrieval_agent._live_lock:
            retrieval_agent._live_runs.discard("run-stop-test")

    assert not ws_dir.exists()
    assert "sess-ret-1" in state["deleted_sessions"]
    assert "ws-ret-1" in state["deleted_workspaces"]
    with Session(get_engine()) as session:
        assert session.get(TaskRetrievalRun, "run-stop-test") is None


def test_startup_recovery_interrupts_dsh_retrieval_without_reprompting(retrieval_env, monkeypatch):
    state = _install_mock_dsh(monkeypatch)
    task_stream.discard(retrieval_env["task_id"])
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        assert task is not None
        run = TaskRetrievalRun(
            id="run-orphan-1",
            task_id=task.id,
            task_created_at=task.created_at,
            status="running",
            dsh_session_id="sess-ret-1",
            prompt_started=True,
        )
        session.add(run)
        session.commit()

    recovered = task_jobs.recover_generation_jobs()
    assert retrieval_env["task_id"] not in recovered

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        run = session.get(TaskRetrievalRun, "run-orphan-1")
        assert task is not None and task.status == "failed"
        assert "进程重启中断" in (task.error_message or "")
        assert run is not None and run.status == "interrupted"
        assert run.error_category == "process_interrupted"
    # Verify no new prompt was sent during recovery.
    assert state["prompt_body"] is None


def test_gateway_default_stream_keeps_tool_results_hidden():
    body = "".join(
        [
            _sse_frame("tool_call", {"id": "c1", "name": "mcp__casegen_wiki__wiki_search", "arguments": {"query": "secret"}}),
            _sse_frame("tool_result", {"id": "c1", "result": "{\"secret\": true}"}),
            _sse_frame("delta", {"delta": "final"}),
            _sse_frame("turn_end", {"reason": "completed"}),
        ]
    )
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body.encode("utf-8"))
    )
    stats = agent_gateway.DshTurnStats()
    events = list(agent_gateway.stream_prompt("s1", "hi", stats=stats, transport=transport))
    assert stats.tool_call_frames == 1
    assert stats.tool_result_frames == 1
    assert all(ev.kind != "tool_result" for ev in events)
    assert all("secret" not in json.dumps(ev.as_dict(), ensure_ascii=False) for ev in events)


def test_tool_ledger_unwraps_dsh_text_block_wrapper():
    ledger = retrieval_agent.ToolLedger()
    ledger.record(
        {
            "kind": "tool_call",
            "id": "call-wrap-1",
            "name": "mcp__casegen_wiki__wiki_search",
            "arguments": {"projectId": ALLOWED_PROJECT_ID, "query": "收盘价"},
        }
    )
    inner_search = {
        "projectId": ALLOWED_PROJECT_ID,
        "query": "收盘价",
        "results": [
            {
                "path": "规则.docx",
                "title": "收盘价",
                "snippet": "收盘价通过收盘集合竞价产生。",
                "chunkId": 321,
                "headingPath": "4.1.3",
                "score": 8.5,
            }
        ],
    }
    # Real dsh-web-service emits {"type":"text","text":"<json>"} as result text.
    wrapped = json.dumps({"type": "text", "text": json.dumps(inner_search, ensure_ascii=False)}, ensure_ascii=False)
    ledger.record({"kind": "tool_result", "id": "call-wrap-1", "result": wrapped, "is_error": False})
    srec, sec = ledger.lookup(ALLOWED_PROJECT_ID, 321)
    assert srec is not None and sec is None
    assert srec["snippet"] == "收盘价通过收盘集合竞价产生。"


def test_dsh_agent_repairs_malformed_json_in_same_session(retrieval_env, monkeypatch):
    turn_index = {"n": 0}
    search_payload = {
        "projectId": ALLOWED_PROJECT_ID,
        "query": "单笔成交金额",
        "results": [
            {
                "path": "补充说明.md",
                "title": "单笔成交金额",
                "snippet": "单笔成交金额 = 成交价格 × 成交数量。",
                "chunkId": 54,
                "headingPath": "2.1 单笔成交金额",
                "score": 9.2,
            }
        ],
    }
    valid_json = {
        "schema_version": "retrieval-result.v1",
        "status": "ready",
        "search_plan": ["单笔成交金额计算口径"],
        "hits": [
            {
                "external_project_id": ALLOWED_PROJECT_ID,
                "chunk_id": 54,
                "document_path": "补充说明.md",
                "title": "单笔成交金额",
                "heading_path": "2.1 单笔成交金额",
                "evidence_mode": "snippet",
                "relevance": "high",
                "reason": "单笔成交金额核心口径",
            }
        ],
        "dropped_noise": [],
        "knowledge_gaps": [],
    }

    def ok(data):
        return httpx.Response(200, json={"ok": True, "data": data})

    ws = {"path": None}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/models"):
            return ok({"defaultModel": {"provider": "magpie", "model": "group/deepseek-flash"},
                       "models": [{"provider": "magpie", "id": "group/deepseek-flash"}]})
        if path.endswith("/presets"):
            return ok({"presets": [{"id": "casegen-retrieval"}]})
        if path.endswith("/workspaces") and request.method == "POST":
            ws["path"] = json.loads(request.content)["path"]
            return ok({"id": "ws-rep-1"})
        if path.endswith("/sessions") and request.method == "POST":
            return ok({"sessionId": "sess-rep-1"})
        if path.endswith("/permission"):
            return ok({})
        if path.endswith("/sessions/sess-rep-1") and request.method == "GET":
            return ok({"cwd": ws["path"], "agentPreset": "casegen-retrieval",
                       "model": {"provider": "magpie", "model": "group/deepseek-flash"}})
        if path.endswith("/prompt-stream"):
            turn_index["n"] += 1
            if turn_index["n"] == 1:
                wrapped = json.dumps({"type": "text", "text": json.dumps(search_payload, ensure_ascii=False)}, ensure_ascii=False)
                frames = [
                    _sse_frame("connected", {"sessionId": "sess-rep-1"}),
                    _sse_frame("tool_call", {"id": "c1", "name": "mcp__casegen_wiki__wiki_search",
                                             "arguments": {"projectId": ALLOWED_PROJECT_ID, "query": "单笔成交金额"}}),
                    _sse_frame("tool_result", {"id": "c1", "result": wrapped}),
                    # Malformed JSON typo like deepseek occasionally emits at the tail
                    _sse_frame("delta", {"delta": '{"schema_version": "retrieval-result.v1", "status": "ready", "hits": [], "knowledge_gaps": ["a"}, "b"]}'}),
                    _sse_frame("turn_end", {"reason": "completed"}),
                ]
            else:
                frames = [
                    _sse_frame("connected", {"sessionId": "sess-rep-1"}),
                    _sse_frame("delta", {"delta": json.dumps(valid_json, ensure_ascii=False)}),
                    _sse_frame("turn_end", {"reason": "completed"}),
                ]
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content="".join(frames).encode("utf-8"))
        return ok({})

    agent_gateway.set_default_transport(httpx.MockTransport(handler))
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        out = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert out.status == "awaiting_confirmation"
        assert turn_index["n"] == 2
        cp = session.exec(select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)).first()
        assert cp is not None
        snap = json.loads(cp.retrieval_json)
        assert snap["agent_retrieval"]["json_repaired"] is True
        assert snap["agent_retrieval"]["ledger"]["unique_search_chunks"] == 1


def _use_weknora_source(retrieval_env):
    with Session(get_engine()) as session:
        source = session.get(ProjectKnowledgeSource, retrieval_env["source_id"])
        source.provider_type = "weknora"
        session.add(source)
        session.commit()


def _weknora_records(kb_id=ALLOWED_PROJECT_ID):
    return [{"server_name": "weknora", "tool": "search_knowledge", "evidence": [{
        "knowledge_base_id": kb_id, "knowledge_id": WEKNORA_DOCUMENT_ID,
        "chunk_id": WEKNORA_CHUNK_ID, "title": "收盘价规则",
        "content": "第4.1.3条：收盘价通过收盘集合竞价产生。", "score": 0.9,
    }]}]


def test_weknora_task_scope_and_canonical_evidence_reach_confirmation(retrieval_env, monkeypatch):
    from app.services.retrieval_scope import SCOPE_FILE

    _use_weknora_source(retrieval_env)
    # Bindings in another project must never enter this task's trusted scope.
    with Session(get_engine()) as session:
        foreign = Project(name="其他空间", slug="foreign-weknora", is_public=True)
        session.add(foreign)
        session.flush()
        session.add(ProjectKnowledgeSource(project_id=foreign.id, name="其他库", provider_type="weknora",
            config_json=json.dumps({"external_project_id": FOREIGN_PROJECT_ID})))
        session.commit()
    final = {"schema_version": "retrieval-result.v1", "status": "ready", "hits": [{
        "external_project_id": ALLOWED_PROJECT_ID, "chunk_id": WEKNORA_CHUNK_ID,
    }, {"external_project_id": FOREIGN_PROJECT_ID, "chunk_id": WEKNORA_CHUNK_ID}]}
    state = _install_mock_dsh(monkeypatch, scoped_records=_weknora_records(), sse_frames=[
        _sse_frame("connected", {"sessionId": "sess-ret-1"}),
        _sse_frame("delta", {"delta": json.dumps(final)}),
        _sse_frame("turn_end", {"reason": "completed"}),
    ])
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        out = run_retrieval_stage(session, task, req, stream_task_id=task.id)
        assert out.status == "awaiting_confirmation"
        scope = json.loads((state["workspace"] / SCOPE_FILE).read_text())
        assert scope["sources"] == [{"provider_type": "weknora", "mcp_server_name": "weknora",
                                      "external_project_id": ALLOWED_PROJECT_ID}]
        assert scope["max_tool_calls"] == 12  # Test override is independent of the default 24.
        citations = session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()
        assert len(citations) == 1
        assert citations[0].file_path == "chunks/" + WEKNORA_CHUNK_ID
        assert "收盘集合竞价" in citations[0].content_excerpt
        assert json.loads(citations[0].external_metadata_json)["provider_type"] == "weknora"
        assert ALLOWED_PROJECT_ID in json.dumps(state["prompt_body"])
        assert FOREIGN_PROJECT_ID not in json.dumps(state["prompt_body"])


@pytest.mark.parametrize("scores", [[0.986, 0.869, 0.089], [0.089, 0.986, 0.869]])
def test_weknora_repeated_queries_keep_best_search_score_and_separate_read_evidence(tmp_path, scores):
    from app.services.retrieval_scope import LEDGER_FILE

    source = retrieval_agent.AllowedWikiSource(1, "WeKnora", "weknora", ALLOWED_PROJECT_ID, "规则库", mcp_server_name="weknora")
    records = []
    for index, score in enumerate(scores):
        record = _weknora_records()[0]
        record["evidence"][0].update(score=score, content=f"查询 {index} 的命中摘要")
        records.append(record)
    read = _weknora_records()[0]
    read["tool"] = "read_document"
    read["evidence"][0].update(score=0, content="读取后补全的原始条款")
    records.append(read)
    (tmp_path / LEDGER_FILE).write_text(json.dumps({"version": 1, "run_id": "scores", "records": records}))
    ledger = retrieval_agent.ToolLedger()
    ledger.load_weknora_evidence(tmp_path, "scores", [source])
    # Loading an updated ledger again must be idempotent, including after a
    # same-session final-output format repair.
    ledger.load_weknora_evidence(tmp_path, "scores", [source])
    search, section = ledger.lookup(ALLOWED_PROJECT_ID, WEKNORA_CHUNK_ID)
    assert search["score"] == max(scores)
    assert search["snippet"] == f"查询 {scores.index(max(scores))} 的命中摘要"
    assert section.merged_content() == "读取后补全的原始条款"
    result, _ = retrieval_agent.parse_and_validate_retrieval_payload(json.dumps({
        "schema_version": "retrieval-result.v1", "status": "ready", "hits": [{
            "external_project_id": ALLOWED_PROJECT_ID, "chunk_id": WEKNORA_CHUNK_ID, "relevance": "high",
        }],
    }), allowed_source_map={ALLOWED_PROJECT_ID: source}, ledger=ledger, max_citations=6)
    assert result.hits[0].score == max(scores)
    assert result.hits[0].evidence_snippet == "读取后补全的原始条款"


@pytest.mark.parametrize("records", [None, _weknora_records(FOREIGN_PROJECT_ID)])
def test_weknora_missing_guard_or_cross_space_ledger_fails_closed(retrieval_env, monkeypatch, records):
    _use_weknora_source(retrieval_env)
    _install_mock_dsh(monkeypatch, scoped_records=records, sse_frames=[
        _sse_frame("connected", {"sessionId": "sess-ret-1"}),
        _sse_frame("delta", {"delta": json.dumps({"schema_version": "retrieval-result.v1", "status": "no_hits", "hits": []})}),
        _sse_frame("turn_end", {"reason": "completed"}),
    ])
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        out = run_retrieval_stage(session, task, req, stream_task_id=task.id)
        assert out.status == "failed"
        run = session.exec(select(TaskRetrievalRun).where(TaskRetrievalRun.task_id == task.id)).one()
        assert run.error_category == "scope_verification"
        assert not session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()


def test_weknora_guard_verified_no_hits_preserves_confirmation(retrieval_env, monkeypatch):
    _use_weknora_source(retrieval_env)
    _install_mock_dsh(monkeypatch, scoped_records=[], sse_frames=[
        _sse_frame("connected", {"sessionId": "sess-ret-1"}),
        _sse_frame("delta", {"delta": json.dumps({"schema_version": "retrieval-result.v1", "status": "no_hits", "hits": []})}),
        _sse_frame("turn_end", {"reason": "completed"}),
    ])
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert run_retrieval_stage(session, task, req, stream_task_id=task.id).status == "awaiting_confirmation"


@pytest.mark.parametrize("case", ["run_id", "symlink", "forged_chunk"])
def test_weknora_ledger_rejects_tampering_and_forged_final_hits(tmp_path, case):
    from app.services.retrieval_scope import LEDGER_FILE

    source = retrieval_agent.AllowedWikiSource(1, "WeKnora", "weknora", ALLOWED_PROJECT_ID, "规则库", mcp_server_name="weknora")
    payload = {"version": 1, "run_id": "run-1", "records": _weknora_records()}
    if case == "run_id":
        payload["run_id"] = "run-other"
    ledger_path = tmp_path / LEDGER_FILE
    if case == "symlink":
        other = tmp_path / "other-ledger.json"
        other.write_text(json.dumps(payload))
        ledger_path.symlink_to(other)
    else:
        ledger_path.write_text(json.dumps(payload))
    ledger = retrieval_agent.ToolLedger()
    if case != "forged_chunk":
        with pytest.raises(retrieval_agent.RetrievalExecutionError, match="账本"):
            ledger.load_weknora_evidence(tmp_path, "run-1", [source])
    else:
        ledger.load_weknora_evidence(tmp_path, "run-1", [source])
        with pytest.raises(retrieval_agent.RetrievalExecutionError) as error:
            retrieval_agent.parse_and_validate_retrieval_payload(json.dumps({
                "schema_version": "retrieval-result.v1", "status": "ready", "hits": [{
                    "external_project_id": ALLOWED_PROJECT_ID, "chunk_id": FOREIGN_PROJECT_ID,
                }],
            }), allowed_source_map={ALLOWED_PROJECT_ID: source}, ledger=ledger, max_citations=15)
        assert error.value.category == "no_verified_hits"


def _add_lexiang_source(retrieval_env: dict) -> int:
    with Session(get_engine()) as session:
        src = ProjectKnowledgeSource(
            project_id=retrieval_env["project_id"],
            name="乐享业务知识库",
            provider_type="lexiang",
            base_url="https://lxapi.lexiangla.com",
            auth_type="oauth2_client_credentials",
            credentials_json=json.dumps({"app_key": "k", "app_secret": "s"}),
            config_json=json.dumps({"external_project_id": "space:sp_test_01", "top_k": 6}, ensure_ascii=False),
            priority=20,
            weight=1.0,
            enabled=True,
        )
        session.add(src)
        session.commit()
        session.refresh(src)
        return int(src.id)


def test_hybrid_retrieval_merges_mcp_agent_and_api_provider_with_statuses(retrieval_env, monkeypatch):
    _use_weknora_source(retrieval_env)
    lexiang_id = _add_lexiang_source(retrieval_env)
    _install_mock_dsh(
        monkeypatch,
        scoped_records=_weknora_records(),
        sse_frames=[
            _sse_frame("connected", {"sessionId": "sess-ret-1"}),
            _sse_frame(
                "delta",
                {
                    "delta": json.dumps(
                        {
                            "schema_version": "retrieval-result.v1",
                            "status": "ready",
                            "hits": [
                                {
                                    "external_project_id": ALLOWED_PROJECT_ID,
                                    "chunk_id": WEKNORA_CHUNK_ID,
                                    "relevance": "high",
                                    "reason": "直接定义收盘价规则",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    )
                },
            ),
            _sse_frame("turn_end", {"reason": "completed"}),
            _sse_frame("done", "[DONE]"),
        ],
    )

    from app.services.knowledge_providers.lexiang import LexiangProvider

    def fake_lexiang_search(self, source, query, *, top_k=None):
        return [
            KnowledgeHit(
                chunk_id="lx-101",
                title="乐享-停牌与收盘价补充说明",
                file_path="lexiang/close-price",
                document_path="lexiang/close-price",
                score=0.95,
                snippet="停牌当日无成交时沿用前收盘价",
                evidence_snippet="停牌当日无成交时沿用前收盘价",
                raw={"url": "https://lexiangla.com/docs/101"},
            )
        ]

    monkeypatch.setattr(LexiangProvider, "search", fake_lexiang_search)

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        out = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert out.status == "awaiting_confirmation"

        citations = session.exec(
            select(TaskCitation).where(TaskCitation.task_id == task.id).order_by(TaskCitation.id.asc())
        ).all()
        assert len(citations) == 2
        metas = [json.loads(c.external_metadata_json or "{}") for c in citations]
        assert {m.get("retrieval_mode") for m in metas} == {"agent_mcp", "provider_api"}
        # Lexiang hit score 0.95 > WeKnora hit score 0.88 -> ranked first
        assert citations[0].knowledge_source_id == lexiang_id
        assert citations[1].knowledge_source_id == retrieval_env["source_id"]

        cp = session.exec(
            select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)
        ).one()
        snap = json.loads(cp.retrieval_json)
        assert snap["knowledge_status"] == "ready"
        assert snap["agent_retrieval"]["hybrid"] is True
        statuses = snap["source_statuses"]
        assert len(statuses) == 2
        by_sid = {st["source_id"]: st for st in statuses}
        assert by_sid[retrieval_env["source_id"]]["mode"] == "agent_mcp"
        assert by_sid[retrieval_env["source_id"]]["status"] == "succeeded"
        assert by_sid[retrieval_env["source_id"]]["hit_count"] == 1
        assert by_sid[lexiang_id]["mode"] == "provider_api"
        assert by_sid[lexiang_id]["status"] == "succeeded"
        assert by_sid[lexiang_id]["hit_count"] == 1

        events = session.exec(select(TaskEvent).where(TaskEvent.task_id == task.id)).all()
        assert any("Agent 1 条，接口 1 条" in e.message for e in events)

    app = create_app()
    client = TestClient(app)
    resp = client.get(f"/api/tasks/{retrieval_env['task_id']}/retrieval-checkpoint")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["source_statuses"]) == 2
    assert {s["mode"] for s in body["source_statuses"]} == {"agent_mcp", "provider_api"}


def test_hybrid_retrieval_keeps_agent_hits_when_api_source_fails(retrieval_env, monkeypatch):
    _use_weknora_source(retrieval_env)
    lexiang_id = _add_lexiang_source(retrieval_env)
    _install_mock_dsh(
        monkeypatch,
        scoped_records=_weknora_records(),
        sse_frames=[
            _sse_frame("connected", {"sessionId": "sess-ret-1"}),
            _sse_frame(
                "delta",
                {
                    "delta": json.dumps(
                        {
                            "schema_version": "retrieval-result.v1",
                            "status": "ready",
                            "hits": [
                                {
                                    "external_project_id": ALLOWED_PROJECT_ID,
                                    "chunk_id": WEKNORA_CHUNK_ID,
                                    "relevance": "high",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    )
                },
            ),
            _sse_frame("turn_end", {"reason": "completed"}),
            _sse_frame("done", "[DONE]"),
        ],
    )

    from app.services.knowledge_providers.base import KnowledgeProviderError
    from app.services.knowledge_providers.lexiang import LexiangProvider

    def fail_lexiang(self, source, query, *, top_k=None):
        raise KnowledgeProviderError("timeout", "乐享检索超时")

    monkeypatch.setattr(LexiangProvider, "search", fail_lexiang)

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        out = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert out.status == "awaiting_confirmation"

        citations = session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()
        assert len(citations) == 1
        assert citations[0].knowledge_source_id == retrieval_env["source_id"]

        cp = session.exec(
            select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)
        ).one()
        snap = json.loads(cp.retrieval_json)
        assert snap["knowledge_status"] == "ready"
        assert any(w["source_id"] == lexiang_id and w["category"] == "timeout" for w in snap["source_warnings"])
        by_sid = {st["source_id"]: st for st in snap["source_statuses"]}
        assert by_sid[retrieval_env["source_id"]]["status"] == "succeeded"
        assert by_sid[lexiang_id]["status"] == "failed"
        assert by_sid[lexiang_id]["warning_category"] == "timeout"


def test_hybrid_retrieval_keeps_api_hits_when_agent_fails_without_fallback(retrieval_env, monkeypatch):
    _use_weknora_source(retrieval_env)
    lexiang_id = _add_lexiang_source(retrieval_env)
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_FALLBACK_TO_STANDARD", False)
    # Missing casegen-retrieval preset causes Agent failure.
    _install_mock_dsh(monkeypatch, presets=[{"id": "ptc"}])

    from app.services.knowledge_providers.lexiang import LexiangProvider

    monkeypatch.setattr(
        LexiangProvider,
        "search",
        lambda self, source, query, *, top_k=None: [
            KnowledgeHit(
                chunk_id="lx-202",
                title="乐享兜底命中文档",
                file_path="lexiang/doc-202",
                document_path="lexiang/doc-202",
                score=0.82,
                snippet="来自乐享接口的命中内容",
                evidence_snippet="来自乐享接口的命中内容",
            )
        ],
    )

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        out = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert out.status == "awaiting_confirmation"

        citations = session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()
        assert len(citations) == 1
        assert citations[0].knowledge_source_id == lexiang_id

        cp = session.exec(
            select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)
        ).one()
        snap = json.loads(cp.retrieval_json)
        assert snap["knowledge_status"] == "ready"
        by_sid = {st["source_id"]: st for st in snap["source_statuses"]}
        assert by_sid[retrieval_env["source_id"]]["mode"] == "agent_mcp"
        assert by_sid[retrieval_env["source_id"]]["status"] == "failed"
        assert by_sid[lexiang_id]["mode"] == "provider_api"
        assert by_sid[lexiang_id]["status"] == "succeeded"


def test_hybrid_retrieval_agent_fallback_merges_with_api_source(retrieval_env, monkeypatch):
    _use_weknora_source(retrieval_env)
    lexiang_id = _add_lexiang_source(retrieval_env)
    monkeypatch.setattr(config, "RETRIEVAL_AGENT_FALLBACK_TO_STANDARD", True)
    _install_mock_dsh(monkeypatch, presets=[{"id": "ptc"}])

    from app.services.knowledge_providers.lexiang import LexiangProvider
    from app.services.knowledge_providers.weknora import WeKnoraProvider

    monkeypatch.setattr(
        WeKnoraProvider,
        "search",
        lambda self, source, query, *, top_k=None: [
            KnowledgeHit(
                chunk_id=WEKNORA_CHUNK_ID,
                title="WeKnora 回退接口命中",
                file_path="chunks/wk-1",
                document_path="chunks/wk-1",
                score=0.80,
                snippet="WeKnora 标准接口回退结果",
                evidence_snippet="WeKnora 标准接口回退结果",
            )
        ],
    )
    monkeypatch.setattr(
        LexiangProvider,
        "search",
        lambda self, source, query, *, top_k=None: [
            KnowledgeHit(
                chunk_id="lx-303",
                title="乐享接口命中",
                file_path="lexiang/doc-303",
                document_path="lexiang/doc-303",
                score=0.90,
                snippet="乐享接口结果",
                evidence_snippet="乐享接口结果",
            )
        ],
    )

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        out = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert out.status == "awaiting_confirmation"

        citations = session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()
        assert len(citations) == 2
        cp = session.exec(
            select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task.id)
        ).one()
        snap = json.loads(cp.retrieval_json)
        by_sid = {st["source_id"]: st for st in snap["source_statuses"]}
        assert by_sid[retrieval_env["source_id"]]["status"] == "fallback_api"
        assert by_sid[retrieval_env["source_id"]]["hit_count"] == 1
        assert by_sid[lexiang_id]["status"] == "succeeded"
        assert by_sid[lexiang_id]["hit_count"] == 1


def test_merge_search_results_dedups_and_prefers_agent_mode():
    from app.services.knowledge_providers.base import SourceRetrievalStatus
    from app.services.pipeline.retrieval import _merge_search_results

    agent_res = ProjectKnowledgeSearchResult(
        configured=True,
        empty_reason="none",
        hits=[
            KnowledgeHit(
                source_id=1,
                source_name="WeKnora",
                provider_type="weknora",
                chunk_id="c-1",
                title="规则A",
                file_path="a.md",
                score=0.85,
                weighted_score=0.85,
                snippet="Agent 补读后的完整条款内容",
                raw={"retrieval_mode": "agent_mcp"},
            )
        ],
        source_statuses=[
            SourceRetrievalStatus(
                source_id=1,
                source_name="WeKnora",
                provider_type="weknora",
                mode="agent_mcp",
                status="succeeded",
                hit_count=1,
            )
        ],
    )
    api_res = ProjectKnowledgeSearchResult(
        configured=True,
        empty_reason="none",
        hits=[
            KnowledgeHit(
                source_id=1,
                source_name="WeKnora",
                provider_type="weknora",
                chunk_id="c-1",
                title="规则A",
                file_path="a.md",
                score=0.85,
                weighted_score=0.85,
                snippet="接口返回的短片段",
                raw={"retrieval_mode": "provider_api"},
            ),
            KnowledgeHit(
                source_id=2,
                source_name="乐享",
                provider_type="lexiang",
                chunk_id="lx-1",
                title="规则B",
                file_path="b.md",
                score=0.70,
                weighted_score=0.70,
                snippet="乐享补充规则",
                raw={"retrieval_mode": "provider_api"},
            ),
        ],
        source_statuses=[
            SourceRetrievalStatus(
                source_id=2,
                source_name="乐享",
                provider_type="lexiang",
                mode="provider_api",
                status="succeeded",
                hit_count=1,
            )
        ],
    )

    merged = _merge_search_results([agent_res, api_res], source_order=[2, 1])
    assert len(merged.hits) == 2
    assert merged.hits[0].chunk_id == "c-1"
    assert merged.hits[0].raw["retrieval_mode"] == "agent_mcp"
    assert merged.hits[1].chunk_id == "lx-1"
    assert [st.source_id for st in merged.source_statuses] == [2, 1]
    assert merged.source_statuses[0].hit_count == 1
    assert merged.source_statuses[1].hit_count == 1


def test_agent_retrieval_enforces_per_source_top_k_limit(retrieval_env, monkeypatch):
    _use_weknora_source(retrieval_env)
    with Session(get_engine()) as session:
        src = session.get(ProjectKnowledgeSource, retrieval_env["source_id"])
        assert src is not None
        cfg = json.loads(src.config_json or "{}")
        cfg["top_k"] = 2
        src.config_json = json.dumps(cfg, ensure_ascii=False)
        session.add(src)
        session.commit()

    chunk_ids = [
        "44444444-4444-4444-8444-444444444441",
        "44444444-4444-4444-8444-444444444442",
        "44444444-4444-4444-8444-444444444443",
    ]
    scoped_records = [
        {
            "server_name": "weknora",
            "tool": "search_knowledge",
            "evidence": [
                {
                    "knowledge_base_id": ALLOWED_PROJECT_ID,
                    "knowledge_id": WEKNORA_DOCUMENT_ID,
                    "chunk_id": cid,
                    "title": f"收盘价条款 {idx + 1}",
                    "content": f"条款内容 {idx + 1}",
                    "score": 0.95 - idx * 0.05,
                }
                for idx, cid in enumerate(chunk_ids)
            ],
        }
    ]
    state = _install_mock_dsh(
        monkeypatch,
        scoped_records=scoped_records,
        sse_frames=[
            _sse_frame("connected", {"sessionId": "sess-ret-1"}),
            _sse_frame(
                "delta",
                {
                    "delta": json.dumps(
                        {
                            "schema_version": "retrieval-result.v1",
                            "status": "ready",
                            "hits": [
                                {
                                    "external_project_id": ALLOWED_PROJECT_ID,
                                    "chunk_id": cid,
                                    "relevance": "high",
                                }
                                for cid in chunk_ids
                            ],
                        },
                        ensure_ascii=False,
                    )
                },
            ),
            _sse_frame("turn_end", {"reason": "completed"}),
            _sse_frame("done", "[DONE]"),
        ],
    )

    with Session(get_engine()) as session:
        task = session.get(GenerationTask, retrieval_env["task_id"])
        req = session.get(Requirement, retrieval_env["requirement_id"])
        assert task is not None and req is not None
        out = run_retrieval_stage(session, task, req, stream_task_id=int(task.id))
        assert out.status == "awaiting_confirmation"
        citations = session.exec(select(TaskCitation).where(TaskCitation.task_id == task.id)).all()
        assert len(citations) == 2

    prompt_text = json.dumps(state["prompt_body"], ensure_ascii=False)
    assert '"top_k": 2' in prompt_text or '\\"top_k\\": 2' in prompt_text
    assert '"max_citations": 2' in prompt_text or '\\"max_citations\\": 2' in prompt_text

    # Also verify per-source top_k truncation even when global max_citations is larger.
    source = retrieval_agent.AllowedWikiSource(
        1, "WeKnora", "weknora", ALLOWED_PROJECT_ID, "规则库", mcp_server_name="weknora", top_k=2
    )
    ledger = retrieval_agent.ToolLedger()
    for idx, cid in enumerate(chunk_ids):
        ledger.search_records[(ALLOWED_PROJECT_ID, cid)] = {
            "project_id": ALLOWED_PROJECT_ID,
            "chunk_id": cid,
            "title": f"条款 {idx + 1}",
            "path": f"chunks/{cid}",
            "snippet": f"正文 {idx + 1}",
            "score": 0.9 - idx * 0.1,
        }
    res, audit = retrieval_agent.parse_and_validate_retrieval_payload(
        json.dumps(
            {
                "schema_version": "retrieval-result.v1",
                "status": "ready",
                "hits": [
                    {"external_project_id": ALLOWED_PROJECT_ID, "chunk_id": cid, "relevance": "high"}
                    for cid in chunk_ids
                ],
            },
            ensure_ascii=False,
        ),
        allowed_source_map={ALLOWED_PROJECT_ID: source},
        ledger=ledger,
        max_citations=15,
    )
    assert len(res.hits) == 2
    assert audit["dropped_over_top_k_count"] == 1
