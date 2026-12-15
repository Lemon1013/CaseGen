"""Offline review snapshots, DSH transport, ownership and recovery contracts."""

import json
import threading
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db, run_versioned_migrations
from app.models.entities import (
    CaseDraft, DraftTestPointLink, GenerationTask, ModelConfig, PromptTemplate,
    Requirement, ReviewResult, TaskCitation, TaskEvent, TaskRetrievalCheckpoint,
    TaskReviewRun, TaskTestPointCheckpoint, TestPoint as PointRow, TestPointCitation as PointCitationRow,
)
from app.services import agent_gateway, review_agent, task_jobs
from app.services.pipeline.review import run_review
from app.services.review_parse import validate_agent_review_payload
from app.services.review_snapshot import capture_review_input, publish_snapshot, review_run_dir


PAYLOAD = {"score": 88, "verdict": "pass", "issues": [], "missing_scenarios": [],
           "prompt_improvement_hints": ["验证回滚状态"], "ready_for_final": True}


@pytest.fixture
def review_env(tmp_app_data, monkeypatch):
    init_db()
    monkeypatch.setattr(config, "REVIEW_EXECUTOR", "dsh")
    monkeypatch.setattr(config, "REVIEW_AGENT_PRESET", "casegen-review")
    monkeypatch.setattr(config, "REVIEW_AGENT_MODEL", "")
    monkeypatch.setattr(config, "AGENT_ENABLED", True)
    monkeypatch.setattr(config, "FINAL_SCORE_THRESHOLD", 80)
    agent_gateway.auth_circuit.reset()
    with Session(get_engine()) as s:
        req = Requirement(title="超时回滚", description="超时后回滚，成功后只提交一次。")
        s.add(req)
        s.flush()
        task = GenerationTask(requirement_id=req.id, status="generated")
        s.add(task)
        s.flush()
        draft = CaseDraft(task_id=task.id, version=1, content_md=(
            "## TC-001 超时回滚\n优先级：P1\n关联测试点：TP-001\n"
            "步骤：制造超时。\n预期：回滚成功，依据 [E1]。\n"
        ))
        rule = PromptTemplate(name="review-agent-test", type="review", version=1,
                              content="证据正确性35分；可执行25分；覆盖25分；清晰15分。", is_active=True)
        s.add(draft)
        s.add(rule)
        s.add(ModelConfig(name="offline", base_url="https://example.invalid/v1", api_key="test",
                          model_name="offline", is_default=True))
        citations = [TaskCitation(task_id=task.id, title=f"规则{i}", path=f"rule{i}.md",
                                  citation_type="external", snippet=f"确认的证据{i}。") for i in (1, 2)]
        s.add_all(citations)
        s.flush()
        retrieval = TaskRetrievalCheckpoint(task_id=task.id, status="confirmed",
            selected_citation_ids_json=json.dumps([c.id for c in citations]),
            retrieval_json=json.dumps({"context": {"citations": [
                {"task_citation_id": c.id, "label": f"[E{i}]", "snippet": c.snippet,
                 "title": c.title, "path": c.path} for i, c in enumerate(citations, 1)
            ]}}))
        s.add(retrieval)
        s.flush()
        checkpoint = TaskTestPointCheckpoint(task_id=task.id, status="confirmed",
                                             retrieval_checkpoint_id=retrieval.id)
        s.add(checkpoint)
        s.flush()
        points = [PointRow(task_id=task.id, checkpoint_id=checkpoint.id,
                             stable_key=f"TP-00{i}", title=f"测试点{i}", is_excluded=i == 2)
                  for i in (1, 2)]
        s.add_all(points)
        s.flush()
        s.add_all([PointCitationRow(test_point_id=p.id, citation_id=c.id) for p, c in zip(points, citations)])
        s.add(DraftTestPointLink(draft_id=draft.id, case_key="TC-001", test_point_id=points[0].id))
        s.commit()
        ids = {"task": task.id, "draft": draft.id, "requirement": req.id, "rule": rule.id,
               "citations": [c.id for c in citations], "checkpoint": checkpoint.id}
    yield ids
    agent_gateway.auth_circuit.reset()


def install_dsh(monkeypatch, *, payload=None, mode="ok", before_prompt=None, stream=None,
                reasoning_effort=None):
    state = {"calls": [], "uploaded": {}, "prompts": 0, "cancels": 0, "workspace": None}

    def response(data):
        return httpx.Response(200, json={"ok": True, "data": data})

    def handler(request):
        path = request.url.path
        state["calls"].append((request.method, path))
        if path.endswith("/models"):
            default = {"provider": "test", "model": "model"}
            model = {"provider": "test", "id": "model"}
            if reasoning_effort is not None:
                default["reasoningEffort"] = reasoning_effort
                model["reasoning"] = {"efforts": [{"id": "off"}, {"id": "high"}]}
            return response({"defaultModel": default, "models": [model]})
        if path.endswith("/presets"):
            return response({"presets": [{"id": "casegen-review"}]})
        if path.endswith("/workspaces"):
            state["workspace"] = Path(json.loads(request.content)["path"])
            return response({"id": "ws-test"})
        if path.endswith("/sessions"):
            body = json.loads(request.content)
            assert body["agentPreset"] == "casegen-review"
            assert body["provider"] == "test" and body["model"] == "model"
            state["session_body"] = body
            return response({"sessionId": "session-test"})
        if path.endswith("/permission"):
            return response({})
        if request.method == "GET" and path.endswith("/sessions/session-test"):
            model = {"provider": "test", "model": "model"}
            if reasoning_effort is not None and mode != "reasoning_mismatch":
                model["reasoningEffort"] = reasoning_effort
            return response({"cwd": str(state["workspace"]), "agentPreset": "casegen-review",
                             "model": model})
        if path.endswith("/files"):
            name = request.url.params["filename"]
            if mode == "upload_error":
                return response({"files": []})
            returned_name = "draft-1.md" if name == "draft.md" else name
            result_path = state["workspace"] / returned_name
            if mode == "outside_path":
                result_path = state["workspace"].parent / "outside.md"
            state["uploaded"][name] = {"path": str(result_path), "content": request.content}
            return response({"files": [{"path": str(result_path)}]})
        if path.endswith("/prompt-stream"):
            state["prompts"] += 1
            if before_prompt:
                before_prompt()
            if mode == "network_error":
                raise httpx.ReadTimeout("secret upstream URL must not be exposed")
            if stream is not None:
                return httpx.Response(200, stream=stream, headers={"content-type": "text/event-stream"})
            body = (
                'event: delta\ndata: {"delta":"intermediate private commentary"}\n\n'
                'event: tool_call\ndata: {"name":"read","arguments":{"file_path":"private"}}\n\n'
                'event: tool_result\ndata: {"result":"private tool payload"}\n\n'
            )
            content = payload if isinstance(payload, str) else json.dumps(PAYLOAD if payload is None else payload)
            body += "event: delta\ndata: " + json.dumps({"delta": content}) + "\n\n"
            if mode != "incomplete":
                body += 'event: turn_end\ndata: {"reason":"completed"}\n\n'
            return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})
        if path.endswith("/cancel"):
            state["cancels"] += 1
            if hasattr(stream, "cancelled"):
                stream.cancelled.set()
            return response({})
        if request.method == "DELETE":
            return response({})
        raise AssertionError((request.method, path))

    monkeypatch.setattr(agent_gateway, "_default_transport", httpx.MockTransport(handler))
    return state


def execute(ids):
    with Session(get_engine()) as session:
        return run_review(session, ids["task"])


def records(ids):
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, ids["task"])
        runs = session.exec(select(TaskReviewRun).order_by(TaskReviewRun.created_at)).all()
        reports = session.exec(select(ReviewResult).where(ReviewResult.task_id == ids["task"])).all()
        return task, runs, reports


def test_snapshot_immutable_hashes_and_per_point_citation_aliases(review_env):
    first = capture_review_input(get_engine(), review_env["task"])
    second = capture_review_input(get_engine(), review_env["task"])
    assert first.manifest["input_hash"] == second.manifest["input_hash"]
    aliases = json.loads(first.documents["citations.json"])["per_test_point_aliases"]
    assert aliases[0]["labels"]["[E1]"] == review_env["citations"][0]
    assert aliases[1]["labels"]["[E2]"] == review_env["citations"][1]
    assert json.loads(first.documents["citations.json"])["label_scope"] == "task"
    assert first.manifest["scope"]["selected_test_point_count"] == 1
    path = publish_snapshot(first, "a" * 32)
    with Session(get_engine()) as s:
        req = s.get(Requirement, review_env["requirement"])
        req.description = "发生修改"
        s.add(req)
        s.commit()
    assert path.joinpath("requirement.json").read_bytes() == first.documents["requirement.json"]
    assert capture_review_input(get_engine(), review_env["task"]).source_hash != first.source_hash
    with pytest.raises(ValueError):
        publish_snapshot(first, "a" * 32)


def test_complete_review_uploads_manifest_last_and_preserves_api_contract(review_env, monkeypatch):
    state = install_dsh(monkeypatch)
    task = execute(review_env)
    assert task.status == "reviewed"
    _, runs, reports = records(review_env)
    assert len(runs) == len(reports) == 1
    assert runs[0].status == "succeeded" and runs[0].review_result_id == reports[0].id
    assert reports[0].draft_id == review_env["draft"]
    assert json.loads(reports[0].payload_json) == PAYLOAD
    manifest = json.loads(state["uploaded"]["manifest.json"]["content"])
    draft_entry = next(item for item in manifest["materials"] if item["filename"] == "draft.md")
    assert draft_entry["remote_path"].endswith("draft-1.md")
    assert list(state["uploaded"])[-1] == "manifest.json"
    assert state["prompts"] == 1
    local = json.loads(Path(runs[0].snapshot_dir).joinpath("manifest.json").read_text())
    assert all("remote_path" not in item for item in local["materials"])
    with Session(get_engine()) as s:
        event_text = " ".join((e.message or "") + (e.detail_json or "") for e in s.exec(select(TaskEvent)).all())
    assert "private" not in event_text


@pytest.mark.parametrize("mode", ["upload_error", "outside_path", "network_error", "incomplete"])
def test_transport_failures_leave_draft_and_never_reprompt(review_env, monkeypatch, mode):
    state = install_dsh(monkeypatch, mode=mode)
    assert execute(review_env).status == "failed"
    _, runs, reports = records(review_env)
    assert runs[0].status == "failed" and not reports
    assert state["prompts"] == (0 if mode in {"upload_error", "outside_path"} else 1)
    if mode == "incomplete":
        assert json.loads(runs[0].stats_json)["tool_call_frames"] == 1
    with Session(get_engine()) as s:
        assert s.get(CaseDraft, review_env["draft"]) is not None
    assert "secret" not in (records(review_env)[0].error_message or "")


@pytest.mark.parametrize("payload", [
    {}, {**PAYLOAD, "score": True}, {**PAYLOAD, "extra": 1},
    {**PAYLOAD, "issues": ["[一般] TC-999 步骤错误"]},
    {**PAYLOAD, "issues": ["[一般] 用例TC-999步骤错误"]},
    {**PAYLOAD, "missing_scenarios": ["TP-999 无覆盖"]},
    {**PAYLOAD, "missing_scenarios": ["测试点TP-999无覆盖"]},
    {**PAYLOAD, "issues": ["[严重] TC-001 与 [E999] 不一致"]},
    {**PAYLOAD, "ready_for_final": "true"},
    '{"score": 88, "score": 90}',
])
def test_invalid_final_results_do_not_become_unknown_success(review_env, monkeypatch, payload):
    install_dsh(monkeypatch, payload=payload)
    assert execute(review_env).status == "failed"
    _, runs, reports = records(review_env)
    assert runs[0].error_category == "invalid_result" and reports == []


def test_quality_failure_is_successful_execution(review_env, monkeypatch):
    install_dsh(monkeypatch, payload={**PAYLOAD, "score": 30, "verdict": "fail", "ready_for_final": False})
    assert execute(review_env).status == "reviewed"
    _, runs, reports = records(review_env)
    assert runs[0].status == "succeeded" and reports[0].verdict == "fail"


@pytest.mark.parametrize("effort", ["off", "high"])
def test_review_preserves_and_records_dsh_default_reasoning_effort(review_env, monkeypatch, effort):
    state = install_dsh(monkeypatch, reasoning_effort=effort)
    assert execute(review_env).status == "reviewed"
    _, runs, _ = records(review_env)
    assert state["session_body"]["reasoningEffort"] == effort
    assert json.loads(runs[0].config_json)["reasoning_effort"] == effort


@pytest.mark.parametrize("effort,mode", [("invalid", "ok"), ("high", "reasoning_mismatch")])
def test_review_rejects_invalid_or_unapplied_reasoning_before_prompt(review_env, monkeypatch, effort, mode):
    state = install_dsh(monkeypatch, reasoning_effort=effort, mode=mode)
    assert execute(review_env).status == "failed"
    _, runs, reports = records(review_env)
    assert runs[0].error_category == "model_configuration"
    assert state["prompts"] == 0 and not reports


def test_changed_input_rejects_late_report(review_env, monkeypatch):
    def change():
        with Session(get_engine()) as s:
            req = s.get(Requirement, review_env["requirement"])
            req.description += "新增规则"
            s.add(req)
            s.commit()
    install_dsh(monkeypatch, before_prompt=change)
    assert execute(review_env).status == "failed"
    _, runs, reports = records(review_env)
    assert runs[0].status == "superseded" and reports == []


def test_rule_and_threshold_changes_do_not_change_captured_policy(review_env, monkeypatch):
    def change():
        monkeypatch.setattr(config, "FINAL_SCORE_THRESHOLD", 99)
        with Session(get_engine()) as s:
            rule = s.get(PromptTemplate, review_env["rule"])
            rule.content = "新的评审规则"
            rule.is_active = False
            s.add(rule)
            s.commit()
    install_dsh(monkeypatch, before_prompt=change)
    assert execute(review_env).status == "reviewed"
    _, runs, reports = records(review_env)
    assert json.loads(reports[0].payload_json)["ready_for_final"] is True
    assert json.loads(runs[0].config_json)["review_policy"]["final_score_threshold"] == 80


def test_explicit_chat_hook_preserves_old_execution(review_env, monkeypatch):
    state = install_dsh(monkeypatch)
    with Session(get_engine()) as s:
        task = run_review(s, review_env["task"], chat_fn=lambda **kwargs: json.dumps(PAYLOAD))
        assert task.status == "reviewed"
    assert records(review_env)[1] == [] and state["calls"] == []


def test_retry_creates_new_run_and_preserves_failed_input(review_env, monkeypatch):
    install_dsh(monkeypatch, mode="upload_error")
    assert execute(review_env).status == "failed"
    first = records(review_env)[1][0]
    install_dsh(monkeypatch)
    assert execute(review_env).status == "reviewed"
    _, runs, reports = records(review_env)
    assert len(runs) == 2 and len(reports) == 1
    assert runs[0].id != runs[1].id and Path(first.snapshot_dir).exists()


def test_restart_interrupts_dsh_run_without_sending_new_prompt(review_env, monkeypatch):
    state = install_dsh(monkeypatch)
    with Session(get_engine()) as s:
        task = s.get(GenerationTask, review_env["task"])
        task.status = "reviewing"
        s.add(task)
        s.add(TaskReviewRun(task_id=task.id, task_created_at=task.created_at,
                            draft_id=review_env["draft"], draft_version=1, status="running",
                            dsh_session_id="session-old", prompt_started=True))
        s.commit()
    cancelled = threading.Event()
    monkeypatch.setattr(task_jobs, "cancel_review_sessions", lambda ids: cancelled.set())
    assert task_jobs.recover_generation_jobs() == []
    assert cancelled.wait(1)
    task, runs, reports = records(review_env)
    assert task.status == "failed" and runs[0].status == "interrupted"
    assert not reports and state["prompts"] == 0


def test_total_timeout_cancels_stalled_stream(review_env, monkeypatch):
    class StalledStream(httpx.SyncByteStream):
        def __init__(self):
            self.cancelled = threading.Event()

        def __iter__(self):
            yield b'event: connected\ndata: {"sessionId":"session-test"}\n\n'
            assert self.cancelled.wait(2), "watchdog did not cancel"
            yield b'event: turn_end\ndata: {"reason":"cancelled"}\n\n'

    monkeypatch.setattr(config, "REVIEW_AGENT_TIMEOUT_SEC", 0.1)
    state = install_dsh(monkeypatch, stream=StalledStream())
    from app.services.task_locks import task_locks

    with task_locks.hold(review_env["task"]):
        assert execute(review_env).status == "failed"
    assert state["prompts"] == 1 and state["cancels"] >= 1
    assert records(review_env)[1][0].error_category == "timeout"


def test_migration_and_active_run_uniqueness(review_env):
    engine = get_engine()
    with engine.begin() as c:
        c.execute(text("DROP TABLE task_review_runs"))
        c.execute(text("DELETE FROM schema_migrations WHERE version='0007_task_review_runs'"))
    run_versioned_migrations(engine, backup=False)
    with Session(engine) as s:
        task = s.get(GenerationTask, review_env["task"])
        one = TaskReviewRun(task_id=task.id, task_created_at=task.created_at,
                            draft_id=review_env["draft"], draft_version=1)
        s.add(one)
        s.commit()
        s.add(TaskReviewRun(task_id=task.id, task_created_at=task.created_at,
                            draft_id=review_env["draft"], draft_version=1))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
        one.status = "failed"
        s.add(one)
        s.commit()
        s.add(TaskReviewRun(task_id=task.id, task_created_at=task.created_at,
                            draft_id=review_env["draft"], draft_version=1))
        s.commit()
        assert s.get(CaseDraft, review_env["draft"]) is not None


def test_strict_parser_retains_ready_for_final_protection():
    result = validate_agent_review_payload(json.dumps({**PAYLOAD, "issues": ["[严重] TC-001 错误"]}),
        threshold=80, case_keys={"TC-001"}, point_keys=set(), citation_labels=set())
    assert result["ready_for_final"] is False
    result = validate_agent_review_payload(json.dumps({**PAYLOAD, "issues": ["[一般] TC-001. 对照 TP-001."]}),
        threshold=80, case_keys={"TC-001"}, point_keys={"TP-001"}, citation_labels=set())
    assert result["issues"] == ["[一般] TC-001. 对照 TP-001."]


def test_structured_agent_payload_validates_by_fields_without_text_regex():
    raw = json.dumps({
        "score": 88,
        "verdict": "pass",
        "issues": [
            {
                "severity": "严重",
                "case_keys": ["TC-001"],
                "point_keys": ["TP-001"],
                "citations": ["E1"],
                "message": "检查 items[0] 与返回码 [400] 时未校验回滚状态，请补充断言",
            },
            {
                "severity": "一般",
                "case_keys": ["TC-001"],
                "message": "TC-001 步骤描述较简略，请细化输入参数",
            },
        ],
        "missing_scenarios": [
            {
                "point_keys": ["TP-001"],
                "citations": ["[E1]"],
                "message": "缺少数组越界 arr[99] 场景",
            }
        ],
        "prompt_improvement_hints": ["涉及异常回滚时明确校验状态与余额"],
        "ready_for_final": True,
    }, ensure_ascii=False)
    result = validate_agent_review_payload(
        raw,
        threshold=80,
        case_keys={"TC-001"},
        point_keys={"TP-001"},
        citation_labels={"[E1]"},
    )
    assert result["ready_for_final"] is False
    assert result["issues"] == [
        "[严重] TC-001 / TP-001 / [E1]：检查 items[0] 与返回码 [400] 时未校验回滚状态，请补充断言",
        "[一般] TC-001 步骤描述较简略，请细化输入参数",
    ]
    assert result["missing_scenarios"] == ["TP-001 / [E1]：缺少数组越界 arr[99] 场景"]


@pytest.mark.parametrize("payload", [
    {**PAYLOAD, "issues": [{"severity": "致命", "message": "未知严重级别"}]},
    {**PAYLOAD, "issues": [{"severity": "严重", "message": "未知字段", "extra": 1}]},
    {**PAYLOAD, "issues": [{"severity": "一般", "case_keys": ["TC-999"], "message": "越界用例"}]},
    {**PAYLOAD, "issues": [{"severity": "一般", "point_keys": ["TP-999"], "message": "越界测试点"}]},
    {**PAYLOAD, "issues": [{"severity": "一般", "citations": ["[E999]"], "message": "越界引用"}]},
    {**PAYLOAD, "missing_scenarios": [{"point_keys": ["TP-999"], "message": "越界缺失测试点"}]},
    {**PAYLOAD, "missing_scenarios": [{"citations": ["[E999]"], "message": "越界缺失引用"}]},
    {**PAYLOAD, "missing_scenarios": [{"message": "   "}]},
])
def test_structured_agent_payload_rejects_invalid_fields_and_refs(payload):
    with pytest.raises(ValueError):
        validate_agent_review_payload(
            json.dumps(payload, ensure_ascii=False),
            threshold=80,
            case_keys={"TC-001"},
            point_keys={"TP-001"},
            citation_labels={"[E1]"},
        )


def test_legacy_string_payload_handles_spacing_brackets_fences_and_non_citation_numbers():
    fenced = "```\n" + json.dumps({
        **PAYLOAD,
        "verdict": "PASS ",
        "issues": [
            " [ 严重 ] TC-001-步骤2 中 items[0] 与状态码 [400] 未校验 [E1]",
            "【一般】 TC-001-TC-002 步骤重复",
        ],
    }, ensure_ascii=False) + "\n```"
    result = validate_agent_review_payload(
        fenced,
        threshold=80,
        case_keys={"TC-001", "TC-002"},
        point_keys={"TP-001"},
        citation_labels={"[E1]"},
    )
    assert result["verdict"] == "pass"
    assert result["ready_for_final"] is False
    assert result["issues"][0].startswith("[严重] ")
    assert result["issues"][1].startswith("[一般] ")


def test_structured_agent_review_end_to_end_persists_compatible_six_fields(review_env, monkeypatch):
    structured = {
        "score": 76,
        "verdict": "revise",
        "issues": [
            {
                "severity": "严重",
                "case_keys": ["TC-001"],
                "point_keys": ["TP-001"],
                "citations": ["[E1]"],
                "message": "步骤预期未验证回滚后的数组 items[0] 状态，请补充断言",
            }
        ],
        "missing_scenarios": [],
        "prompt_improvement_hints": ["回滚场景需校验最终持久化状态"],
        "ready_for_final": False,
    }
    install_dsh(monkeypatch, payload=structured)
    task = execute(review_env)
    assert task.status == "reviewed"
    assert task.error_message is None
    _, runs, reports = records(review_env)
    assert runs[0].status == "succeeded"
    saved = json.loads(reports[0].payload_json)
    assert set(saved) == {"score", "verdict", "issues", "missing_scenarios", "prompt_improvement_hints", "ready_for_final"}
    assert saved["issues"] == ["[严重] TC-001 / TP-001 / [E1]：步骤预期未验证回滚后的数组 items[0] 状态，请补充断言"]


def test_subset_review_preserves_global_labels_from_bare_snapshot(review_env, monkeypatch):
    """Deselection must not turn a valid global [E2] into local [E1]."""
    from app.services.pipeline.context import _citations_for_point

    selected_id = review_env["citations"][1]
    with Session(get_engine()) as session:
        retrieval = session.exec(select(TaskRetrievalCheckpoint)).one()
        retrieval.selected_citation_ids_json = json.dumps([selected_id])
        snapshot = json.loads(retrieval.retrieval_json)
        snapshot["context"]["citations"][1]["label"] = "E2"
        retrieval.retrieval_json = json.dumps(snapshot)
        session.add(retrieval)
        for link in session.exec(select(PointCitationRow)).all():
            if link.citation_id != selected_id:
                link.citation_id = selected_id
                session.add(link)
        session.commit()
        point = session.exec(select(PointRow).where(PointRow.stable_key == "TP-001")).one()
        generated_evidence = _citations_for_point(session, review_env["task"], point)
        assert "[E2] 规则2" in generated_evidence
        assert "[E1]" not in generated_evidence

    data = capture_review_input(get_engine(), review_env["task"])
    evidence = json.loads(data.documents["citations.json"])
    assert [(item["id"], item["label"]) for item in evidence["citations"]] == [(selected_id, "[E2]")]
    assert all(item["labels"] == {"[E2]": selected_id} for item in evidence["per_test_point_aliases"])
    payload = {**PAYLOAD, "verdict": "revise", "issues": [{
        "severity": "一般", "case_keys": ["TC-001"], "point_keys": ["TP-001"],
        "citations": ["[E2]"], "message": "规则2的边界需要补充。",
    }]}
    state = install_dsh(monkeypatch, payload=payload)
    assert execute(review_env).status == "reviewed"
    assert state["prompts"] == 1
    assert records(review_env)[1][0].status == "succeeded"


def test_retry_after_invalid_result_clears_error_message(review_env, monkeypatch):
    install_dsh(monkeypatch, payload={**PAYLOAD, "issues": ["缺少严重前缀"]})
    failed = execute(review_env)
    assert failed.status == "failed"
    assert failed.error_message == "Agent 评审结果校验失败（invalid_result）：评审问题缺少严重程度前缀，请重试"
    with Session(get_engine()) as session:
        event = session.exec(select(TaskEvent).where(TaskEvent.task_id == review_env["task"]).order_by(TaskEvent.id.desc())).first()
        assert json.loads(event.detail_json)["validation_error"] == "评审问题缺少严重程度前缀"
    install_dsh(monkeypatch)
    recovered = execute(review_env)
    assert recovered.status == "reviewed"
    assert recovered.error_message is None


def test_prose_wrapped_single_json_fence_is_accepted_and_multiple_candidates_rejected():
    wrapped = "已完整读取全部材料，评审结论如下：\n\n```json\n" + json.dumps({
        **PAYLOAD,
        "issues": [{
            "severity": "严重",
            "case_keys": ["TC-001"],
            "point_keys": ["TP-001"],
            "citations": ["[E1]"],
            "message": "预期与 [E1] 相反，且未校验 items[0]。",
        }],
    }, ensure_ascii=False) + "\n```"
    result = validate_agent_review_payload(
        wrapped,
        threshold=80,
        case_keys={"TC-001"},
        point_keys={"TP-001"},
        citation_labels={"[E1]"},
    )
    assert result["ready_for_final"] is False
    assert result["issues"] == ["[严重] TC-001 / TP-001：预期与 [E1] 相反，且未校验 items[0]。"]

    # Multiple fences or truncated fence or multiple objects must still fail.
    for bad in (
        "```json\n" + json.dumps(PAYLOAD) + "\n```\n```json\n" + json.dumps(PAYLOAD) + "\n```",
        "说明\n```json\n" + json.dumps(PAYLOAD),
        json.dumps(PAYLOAD) + "\n" + json.dumps(PAYLOAD),
    ):
        with pytest.raises(ValueError):
            validate_agent_review_payload(
                bad, threshold=80, case_keys={"TC-001"}, point_keys={"TP-001"}, citation_labels={"[E1]"},
            )


@pytest.mark.parametrize("setting,value", [
    ("REVIEW_AGENT_MODEL", "unknown/model"),
    ("REVIEW_AGENT_PRESET", "not-installed"),
    ("AGENT_ENABLED", False),
])
def test_configuration_failure_does_not_fall_back_or_send_prompt(review_env, monkeypatch, setting, value):
    monkeypatch.setattr(config, setting, value)
    state = install_dsh(monkeypatch)
    assert execute(review_env).status == "failed"
    assert records(review_env)[2] == [] and state["prompts"] == 0


def test_legacy_without_checkpoints_and_confirmed_empty_references(review_env, monkeypatch):
    with Session(get_engine()) as s:
        for model in (DraftTestPointLink, PointCitationRow, PointRow, TaskTestPointCheckpoint,
                      TaskRetrievalCheckpoint, TaskCitation):
            for row in s.exec(select(model)).all():
                s.delete(row)
            s.flush()
        s.commit()
    data = capture_review_input(get_engine(), review_env["task"])
    assert data.manifest["compatibility"]["legacy_without_checkpoint"] is True
    assert json.loads(data.documents["citations.json"])["citations"] == []
    install_dsh(monkeypatch)
    assert execute(review_env).status == "reviewed"


def test_confirmed_empty_reference_checkpoint_is_valid(review_env, monkeypatch):
    with Session(get_engine()) as s:
        cp = s.exec(select(TaskRetrievalCheckpoint)).one()
        cp.selected_citation_ids_json = "[]"
        cp.supplemental_text = "基于需求评审"
        s.add(cp)
        for row in s.exec(select(PointCitationRow)).all():
            s.delete(row)
        s.commit()
    data = capture_review_input(get_engine(), review_env["task"])
    assert json.loads(data.documents["citations.json"])["citations"] == []
    state = install_dsh(monkeypatch)
    assert execute(review_env).status == "reviewed" and state["prompts"] == 1


def test_legacy_missing_checkpoint_keeps_existing_draft_point_links(review_env):
    with get_engine().begin() as c:
        c.execute(text("DELETE FROM task_test_point_checkpoints"))
    data = capture_review_input(get_engine(), review_env["task"])
    points = json.loads(data.documents["test_points.json"])["points"]
    assert len(points) == 1 and points[0]["stable_key"] == "TP-001"
    assert points[0]["case_keys"] == ["TC-001"]
    assert data.manifest["compatibility"]["legacy_without_checkpoint"] is True


def test_material_limit_fails_before_any_dsh_request(review_env, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 10)
    state = install_dsh(monkeypatch)
    assert execute(review_env).status == "failed"
    assert state["calls"] == []


def test_duplicate_start_does_not_create_second_prompt(review_env, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def wait():
        entered.set()
        assert release.wait(3)

    state = install_dsh(monkeypatch, before_prompt=wait)
    worker = threading.Thread(target=execute, args=(review_env,))
    worker.start()
    try:
        assert entered.wait(3)
        assert execute(review_env).status == "reviewing"
        assert len(records(review_env)[1]) == 1 and state["prompts"] == 1
    finally:
        release.set()
        worker.join(timeout=3)
    assert not worker.is_alive()
    assert records(review_env)[0].status == "reviewed"


def test_live_in_process_run_is_not_interrupted_by_recovery(review_env, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    install_dsh(monkeypatch, before_prompt=lambda: (entered.set(), release.wait(3)))
    worker = threading.Thread(target=execute, args=(review_env,))
    worker.start()
    try:
        assert entered.wait(3)
        assert task_jobs.recover_generation_jobs() == []
        assert records(review_env)[0].status == "reviewing"
    finally:
        release.set()
        worker.join(timeout=3)
    assert records(review_env)[0].status == "reviewed"


def test_task_id_reuse_cannot_accept_or_fail_old_execution(review_env, monkeypatch):
    def replace():
        with Session(get_engine()) as s:
            task = s.get(GenerationTask, review_env["task"])
            # Simulate an external replacement independent of the normal API
            # busy-task deletion protection. Preserve the integer identity.
            from datetime import timedelta
            task.created_at += timedelta(seconds=1)
            s.add(task)
            s.commit()
    install_dsh(monkeypatch, before_prompt=replace)
    execute(review_env)
    task, runs, reports = records(review_env)
    assert task.status == "reviewing" and task.error_message is None
    assert runs[0].status == "superseded" and reports == []


def test_background_and_auto_review_use_same_executor(review_env, monkeypatch):
    from app.services.task_stream import task_stream

    state = install_dsh(monkeypatch)
    with Session(get_engine()) as s:
        task = s.get(GenerationTask, review_env["task"])
        task.status = "retrieving"
        s.add(task)
        s.commit()

    def generated(session, task_id, **kwargs):
        task = session.get(GenerationTask, task_id)
        task.status = "generated"
        session.add(task)
        session.commit()
        return task

    monkeypatch.setattr(task_jobs, "run_generate", generated)
    task_stream.start(review_env["task"], status="retrieving")
    task_jobs.job_generate(review_env["task"], auto_review=True)
    assert records(review_env)[0].status == "reviewed" and state["prompts"] == 1
    with Session(get_engine()) as s:
        task = s.get(GenerationTask, review_env["task"])
        task.status = "reviewing"
        s.add(task)
        s.commit()
    task_jobs.job_review(review_env["task"])
    assert records(review_env)[0].status == "reviewed" and state["prompts"] == 2


def test_existing_response_and_task_deletion_clean_private_runs(review_env, monkeypatch):
    from app.api.tasks import _delete_task_locked, _review_to_out

    install_dsh(monkeypatch)
    execute(review_env)
    _, runs, reports = records(review_env)
    response = _review_to_out(reports[0])
    assert response.payload == PAYLOAD and response.draft_id == review_env["draft"]
    snapshot_root = review_run_dir(runs[0].id)
    with Session(get_engine()) as s:
        assert _delete_task_locked(review_env["task"], s)["ok"] is True
        assert s.exec(select(TaskReviewRun)).all() == []
        assert s.exec(select(ReviewResult)).all() == []
    assert not snapshot_root.exists()


def test_cleanup_does_not_follow_link_to_another_run(review_env):
    first, second = "1" * 32, "2" * 32
    other = review_run_dir(second)
    other.mkdir(parents=True)
    sentinel = other / "keep.txt"
    sentinel.write_text("keep")
    (other.parent / first).symlink_to(other, target_is_directory=True)
    review_agent.cleanup_review_runs([{"id": first}])
    assert sentinel.read_text() == "keep"


@pytest.mark.parametrize("filename", ["../file", "", "a\\b", "a\nb", "."])
def test_gateway_rejects_invalid_upload_names_without_network(monkeypatch, filename):
    state = install_dsh(monkeypatch)
    with pytest.raises(agent_gateway.AgentGatewayError):
        agent_gateway.gateway.upload_file("session", filename, b"body")
    assert state["calls"] == []
