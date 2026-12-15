"""Pipeline-only DSH review execution; no chat messages or browser streams."""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app import config
from app.models.entities import CaseDraft, GenerationTask, ReviewResult, TaskReviewRun
from app.services import agent_gateway
from app.services.review_parse import validate_agent_review_payload
from app.services.review_snapshot import (
    ReviewInput, ReviewSnapshotError, capture_review_input, capture_review_rows, json_bytes,
    publish_snapshot, review_run_dir,
)
from app.services.task_events import append_event
from app.services.task_locks import task_locks
from app.services.task_state import transition

logger = logging.getLogger(__name__)
ACTIVE = frozenset({"preparing", "uploading", "running"})
_live_lock = threading.Lock()
_live_runs: set[str] = set()
_MAX_RESULT_CHARS = 128000


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def active_review_run_ids() -> set[str]:
    with _live_lock:
        return set(_live_runs)


class ReviewExecutionError(RuntimeError):
    def __init__(self, category: str, *, validation_error: str = ""):
        self.category = category
        self.validation_error = validation_error
        super().__init__("Agent 评审未完成，请查看任务事件后重试")


def _owns(task: GenerationTask | None, run: TaskReviewRun) -> bool:
    return bool(task and task.created_at == run.task_created_at and task.status == "reviewing")


def _advance(engine: Engine, run_id: str, **values: Any) -> None:
    with Session(engine) as store:
        if engine.dialect.name == "sqlite":
            store.connection().exec_driver_sql("BEGIN IMMEDIATE")
        run = store.get(TaskReviewRun, run_id)
        if run is None or run.status not in ACTIVE:
            raise ReviewExecutionError("superseded")
        task = store.get(GenerationTask, run.task_id)
        if not _owns(task, run):
            raise ReviewExecutionError("superseded")
        for key, value in values.items():
            setattr(run, key, value)
        store.add(run)
        store.commit()


def _fail(engine: Engine, run_id: str, category: str, *, validation_error: str = "") -> None:
    with Session(engine) as store:
        # Also works for wait=1 callers holding the API's task mutex: the
        # watchdog must be able to fail and cancel them from another thread.
        if engine.dialect.name == "sqlite":
            store.connection().exec_driver_sql("BEGIN IMMEDIATE")
        run = store.get(TaskReviewRun, run_id)
        if run is None or run.status not in ACTIVE:
            return
        task = store.get(GenerationTask, run.task_id)
        run.status = "superseded" if category == "superseded" else "failed"
        run.error_category = category
        run.finished_at = utcnow()
        if _owns(task, run):
            task.status = transition(task.status, "failed")
            task.error_message = f"Agent 评审未完成（{category}），请重试"
            if category == "invalid_result" and validation_error:
                task.error_message = f"Agent 评审结果校验失败（invalid_result）：{validation_error}，请重试"
            store.add(task)
            detail = {"review_run_id": run.id, "category": category}
            if validation_error:
                detail["validation_error"] = validation_error
            append_event(store, task.id, "review", task.error_message, detail=detail)
        store.add(run)
        store.commit()


def cancel_review_sessions(session_ids: list[str]) -> None:
    """Bounded best-effort cleanup; never retry a prompt."""
    with agent_gateway.request_deadline(time.monotonic() + 5):
        for sid in session_ids:
            try:
                agent_gateway.cancel(sid)
            except Exception:
                logger.warning("Agent 评审会话取消失败")


@dataclass
class _Control:
    engine: Engine
    run_id: str
    deadline: float
    stall: float
    last_event: float = field(default_factory=time.monotonic)
    session_id: str = ""
    category: str = ""
    done: threading.Event = field(default_factory=threading.Event)

    def check(self) -> None:
        if self.category:
            raise ReviewExecutionError(self.category)
        if time.monotonic() >= self.deadline:
            raise ReviewExecutionError("timeout")

    def watch(self) -> None:
        while not self.done.wait(0.1):
            now = time.monotonic()
            if now >= self.deadline or now - self.last_event >= self.stall:
                self.category = "timeout" if now >= self.deadline else "stall_timeout"
                try:
                    _fail(self.engine, self.run_id, self.category)
                finally:
                    if self.session_id:
                        cancel_review_sessions([self.session_id])
                return


def _select_model(requested: str) -> tuple[str, str | None]:
    catalog = agent_gateway.list_models()
    if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
        raise ReviewExecutionError("model_configuration")
    choices = {
        f"{row.get('provider')}/{row.get('id')}"
        for row in catalog["models"] if isinstance(row, dict) and row.get("provider") and row.get("id")
    }
    selected = requested
    reasoning_effort = None
    if not selected:
        default = catalog.get("defaultModel") or {}
        if isinstance(default, dict) and default.get("provider") and default.get("model"):
            selected = f"{default['provider']}/{default['model']}"
            reasoning_effort = default.get("reasoningEffort")
        else:
            defaults = [row for row in catalog["models"] if isinstance(row, dict) and row.get("isDefault")]
            if len(defaults) == 1:
                selected = f"{defaults[0].get('provider')}/{defaults[0].get('id')}"
    if selected not in choices:
        raise ReviewExecutionError("model_configuration")
    if reasoning_effort is not None:
        row = next(row for row in catalog["models"] if isinstance(row, dict)
                   and f"{row.get('provider')}/{row.get('id')}" == selected)
        reasoning = row.get("reasoning") or {}
        efforts = reasoning.get("efforts", []) if isinstance(reasoning, dict) else []
        if not isinstance(reasoning_effort, str) or not isinstance(efforts, list) or not any(
            isinstance(effort, dict) and effort.get("id") == reasoning_effort for effort in efforts
        ):
            raise ReviewExecutionError("model_configuration")
    return selected, reasoning_effort


def _workspace(run_id: str) -> Path:
    root = Path(config.agent_workspace_root()).resolve()
    parent = root / "reviews"
    candidate = parent / run_id
    path = candidate.resolve()
    if parent.is_symlink() or candidate.is_symlink() or path != candidate:
        raise ReviewExecutionError("workspace_configuration")
    path.mkdir(parents=True, exist_ok=False, mode=0o700)
    return path


def _remote_path(path: str, workspace: Path) -> str:
    # The first release uses the same filesystem topology as existing DSH
    # sessions. Both lexical and real-path checks reject unexpected responses.
    candidate = Path(path)
    resolved = candidate.resolve()
    if not candidate.is_absolute() or not resolved.is_relative_to(workspace) or resolved == workspace:
        raise ReviewExecutionError("upload_response")
    return path


def _execute(engine: Engine, run_id: str, data: ReviewInput, settings: dict[str, Any]) -> dict[str, Any]:
    with agent_gateway.agent_semaphore.acquire():
        control = _Control(engine, run_id, time.monotonic() + settings["timeout_sec"],
                           float(config.AGENT_STALL_TIMEOUT_SEC))
        watcher = threading.Thread(target=control.watch, name="review-watch-" + run_id[:8], daemon=True)
        watcher.start()
        stats = agent_gateway.DshTurnStats()
        try:
            with agent_gateway.request_deadline(control.deadline):
                control.check()
                model, reasoning_effort = _select_model(settings["requested_model"])
                presets = agent_gateway.gateway.list_presets()
                available = presets.get("presets", []) if isinstance(presets, dict) else []
                if not any(isinstance(row, dict) and row.get("id") == settings["preset"] for row in available):
                    raise ReviewExecutionError("preset_configuration")
                settings = {**settings, "model": model, "reasoning_effort": reasoning_effort,
                            "review_policy": data.manifest["review_policy"]}
                _advance(engine, run_id, status="uploading", config_json=json.dumps(settings), started_at=utcnow())
                workspace = _workspace(run_id)
                _advance(engine, run_id, workspace_dir=str(workspace))
                wid = agent_gateway.gateway.create_workspace(str(workspace), title="casegen-review-" + run_id)
                _advance(engine, run_id, dsh_workspace_id=wid)
                control.last_event = time.monotonic()
                control.check()
                sid = agent_gateway.gateway.create_session(workspace_id=wid, title="CaseGen 评审",
                    model=model, agent_preset=settings["preset"], reasoning_effort=reasoning_effort)
                control.session_id = sid
                _advance(engine, run_id, dsh_session_id=sid)
                agent_gateway.gateway.set_permission(sid, "workspace-write")
                info = agent_gateway.gateway.get_session(sid)
                if not isinstance(info, dict) or info.get("agentPreset") != settings["preset"]:
                    raise ReviewExecutionError("preset_configuration")
                actual_model = info.get("model") or {}
                if not isinstance(actual_model, dict) or f"{actual_model.get('provider')}/{actual_model.get('model')}" != model:
                    raise ReviewExecutionError("model_configuration")
                if reasoning_effort is not None and actual_model.get("reasoningEffort") != reasoning_effort:
                    raise ReviewExecutionError("model_configuration")
                if Path(str(info.get("cwd") or "")).resolve() != workspace:
                    raise ReviewExecutionError("workspace_configuration")
                uploaded = {}
                for filename, content in sorted(data.documents.items()):
                    control.check()
                    path = agent_gateway.gateway.upload_file(sid, filename, content)
                    path = _remote_path(path, workspace)
                    if path in uploaded.values():
                        raise ReviewExecutionError("upload_response")
                    uploaded[filename] = path
                    control.last_event = time.monotonic()
                    _advance(engine, run_id, transport_json=json.dumps({"files": uploaded}))
                manifest = {**data.manifest, "review_run_id": run_id, "materials": [
                    {**item, "remote_path": uploaded[item["filename"]]} for item in data.manifest["materials"]
                ]}
                manifest_path = _remote_path(
                    agent_gateway.gateway.upload_file(sid, "manifest.json", json_bytes(manifest)), workspace,
                )
                if manifest_path in uploaded.values():
                    raise ReviewExecutionError("upload_response")
                control.check()
                _advance(engine, run_id, status="running", prompt_started=True,
                         transport_json=json.dumps({"files": uploaded, "manifest": manifest,
                                                    "manifest_path": manifest_path}))
                prompt = "\n".join([
                    "执行本次 CaseGen 用例评审，按评审 preset 完整检查材料并复核问题。",
                    "任务信息：" + json.dumps({"review_run_id": run_id,
                        "input_hash": data.manifest["input_hash"], "draft": data.manifest["draft"],
                        "manifest_path": manifest_path}, ensure_ascii=False),
                    "先读取 manifest_path，再按清单读取材料和评审规则；review_rules.md 仅提供业务质量标准与评分权重，最终输出格式必须为合法六字段结构化 JSON："
                    "issues 使用 {\"severity\":\"严重|一般|建议\",\"case_keys\":[],\"point_keys\":[],\"citations\":[],\"message\":\"...\"} 对象数组，"
                    "missing_scenarios 使用 {\"point_keys\":[],\"citations\":[],\"message\":\"...\"} 对象数组，"
                    "prompt_improvement_hints 为字符串数组。",
                    "本次 citations.json 的 label_scope 为 task：引用使用任务级统一编号，"
                    "同一 [E#]/[S#] 在不同测试点中指向同一证据，不按测试点重新编号；"
                    "per_test_point_aliases 仅列出各测试点可用的任务级编号，引用子集中的编号空缺属于正常情况。",
                ])
                chunks: list[str] = []
                chars = 0
                completed = False
                for event in agent_gateway.stream_prompt(
                    sid, prompt, model=model, stats=stats,
                    should_stop=lambda: bool(control.category) or time.monotonic() >= control.deadline,
                ):
                    control.check()
                    control.last_event = time.monotonic()
                    if event.kind == "delta":
                        chars += len(event.text)
                        if chars > _MAX_RESULT_CHARS:
                            raise ReviewExecutionError("output_limit")
                        chunks.append(event.text)
                    elif event.kind in {"tool_call", "notice"}:
                        chunks.clear()
                        chars = 0
                    elif event.kind == "failed":
                        raise ReviewExecutionError(event.category or "stream_error")
                    elif event.kind == "completed":
                        completed = True
                        break
                control.check()
                if not completed:
                    raise ReviewExecutionError("stream_incomplete")
                try:
                    return validate_agent_review_payload(
                        "".join(chunks), threshold=data.manifest["review_policy"]["final_score_threshold"],
                        case_keys=set(data.manifest["scope"]["case_keys"]),
                        point_keys={row["stable_key"] for row in json.loads(data.documents["test_points.json"])["points"]},
                        citation_labels=set(data.citation_labels),
                    )
                except ValueError as exc:
                    logger.warning("Agent 评审结果校验失败 run_id=%s reason=%s", run_id, exc)
                    raise ReviewExecutionError("invalid_result", validation_error=str(exc)) from None
        except Exception:
            if control.session_id:
                cancel_review_sessions([control.session_id])
            raise
        finally:
            control.done.set()
            watcher.join(timeout=0.2)
            try:
                with Session(engine) as store:
                    run = store.get(TaskReviewRun, run_id)
                    if run is not None:
                        run.stats_json = json.dumps(asdict(stats))
                        store.add(run)
                        store.commit()
            except Exception:
                logger.warning("Agent 评审统计保存失败")


def _complete(engine: Engine, run_id: str, data: ReviewInput, payload: dict[str, Any]) -> None:
    with Session(engine) as store:
        if engine.dialect.name == "sqlite":
            store.connection().exec_driver_sql("BEGIN IMMEDIATE")
        run = store.get(TaskReviewRun, run_id)
        if run is None or run.status not in ACTIVE:
            raise ReviewExecutionError("superseded")
        task = store.get(GenerationTask, run.task_id)
        if not _owns(task, run):
            raise ReviewExecutionError("superseded")
        try:
            current = capture_review_rows(
                store, run.task_id, review_policy=data.manifest["review_policy"],
                review_rule_content=data.documents["review_rules.md"],
            )
        except (ReviewSnapshotError, ValueError):
            raise ReviewExecutionError("superseded") from None
        if current.source_hash != data.source_hash:
            raise ReviewExecutionError("superseded")
        result = ReviewResult(task_id=run.task_id, draft_id=run.draft_id,
                              score=payload["score"], verdict=payload["verdict"],
                              payload_json=json.dumps(payload, ensure_ascii=False))
        store.add(result)
        store.flush()
        run.status = "succeeded"
        run.finished_at = utcnow()
        run.review_result_id = result.id
        task.status = transition(task.status, "reviewed")
        task.error_message = None
        task.updated_at = utcnow()
        store.add(run)
        store.add(task)
        append_event(store, task.id, "review", f"评审完成 score={result.score} verdict={result.verdict}",
                     detail={"review_run_id": run.id, "draft_id": run.draft_id,
                             "ready_for_final": payload["ready_for_final"]})
        store.commit()


def run_agent_review(session: Session, task_id: int) -> GenerationTask:
    """Use independent short transactions while the request/job session is idle."""
    engine = session.get_bind()
    original = session.get(GenerationTask, task_id)
    if original is None:
        raise ValueError("评审任务不存在")
    session.commit()
    run_id = None
    try:
        with task_locks.hold(task_id), Session(engine) as store:
            task = store.get(GenerationTask, task_id)
            draft = store.exec(select(CaseDraft).where(CaseDraft.task_id == task_id)
                               .order_by(col(CaseDraft.version).desc(), col(CaseDraft.id).desc())).first()
            if task is None or task.status != "reviewing" or draft is None:
                return original
            run = TaskReviewRun(task_id=task_id, task_created_at=task.created_at,
                                draft_id=draft.id, draft_version=draft.version)
            run_id = run.id
            with _live_lock:
                _live_runs.add(run_id)
            store.add(run)
            try:
                store.commit()
            except IntegrityError:
                store.rollback()
                with _live_lock:
                    _live_runs.discard(run_id)
                run_id = None
                session.expire_all()
                return session.get(GenerationTask, task_id)
        settings = {"requested_model": config.REVIEW_AGENT_MODEL,
                    "preset": config.REVIEW_AGENT_PRESET, "timeout_sec": config.REVIEW_AGENT_TIMEOUT_SEC,
                    "expected_bundle_version": "1.0.0"}
        _advance(engine, run_id, config_json=json.dumps(settings))
        if not config.AGENT_ENABLED:
            raise ReviewExecutionError("agent_disabled")
        data = capture_review_input(engine, task_id)
        path = publish_snapshot(data, run_id)
        _advance(engine, run_id, input_hash=data.manifest["input_hash"], source_hash=data.source_hash,
                 draft_id=data.manifest["draft"]["id"], draft_version=data.manifest["draft"]["version"],
                 draft_hash=data.manifest["draft"]["content_sha256"], snapshot_dir=str(path),
                 bindings_json=json.dumps(data.manifest, ensure_ascii=False))
        payload = _execute(engine, run_id, data, settings)
        _complete(engine, run_id, data, payload)
    except Exception as exc:
        if run_id:
            category = exc.category if isinstance(exc, (ReviewExecutionError, agent_gateway.AgentGatewayError)) else "input_error"
            validation_error = exc.validation_error if isinstance(exc, ReviewExecutionError) else ""
            _fail(engine, run_id, category, validation_error=validation_error)
            logger.warning("Agent 评审失败 category=%s error_type=%s", category, type(exc).__name__)
        else:
            raise
    finally:
        if run_id:
            with _live_lock:
                _live_runs.discard(run_id)
    session.expire_all()
    return session.get(GenerationTask, task_id) or original


def interrupt_pending_review(session: Session, task: GenerationTask) -> tuple[bool, list[str]]:
    """Called at startup; live attempts are left alone, others never re-prompt."""
    runs = session.exec(select(TaskReviewRun).where(TaskReviewRun.task_id == task.id,
                                                   TaskReviewRun.status.in_(ACTIVE))).all()
    if not runs:
        return False, []
    if any(run.id in active_review_run_ids() for run in runs):
        return True, []
    ids = []
    for run in runs:
        run.status = "interrupted"
        run.error_category = "process_interrupted"
        run.finished_at = utcnow()
        session.add(run)
        if run.dsh_session_id:
            ids.append(run.dsh_session_id)
    task.status = transition(task.status, "failed")
    task.error_message = "Agent 评审因进程重启中断，请手动重试"
    task.updated_at = utcnow()
    session.add(task)
    append_event(session, task.id, "recovery", task.error_message)
    return True, ids


def cleanup_review_runs(runs: list[dict]) -> None:
    for run in runs:
        try:
            directory = review_run_dir(run["id"])
            if directory.exists():
                shutil.rmtree(directory)
            root = Path(config.agent_workspace_root()).resolve()
            parent = root / "reviews"
            candidate = parent / run["id"]
            workspace = candidate.resolve()
            if (not parent.is_symlink() and not candidate.is_symlink()
                    and workspace == candidate and workspace.exists()):
                shutil.rmtree(workspace)
        except Exception:
            logger.warning("Agent 评审材料清理失败")
    with agent_gateway.request_deadline(time.monotonic() + 5):
        for run in runs:
            if run.get("session_id"):
                agent_gateway.delete_session(run["session_id"])
            if run.get("workspace_id"):
                agent_gateway.delete_workspace(run["workspace_id"])
