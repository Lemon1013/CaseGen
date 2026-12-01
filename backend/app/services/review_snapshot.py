"""Immutable, self-contained input files for pipeline Agent reviews."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from app import config
from app.models.entities import (
    CaseDraft, DraftTestPointLink, GenerationTask, Requirement, ReviewResult,
    TaskCitation, TaskRetrievalCheckpoint, TaskTestPointCheckpoint,
    TestPoint, TestPointCitation,
)
from app.services.case_management import split_case_draft
from app.services.pipeline.common import _resolve_prompt_by_type
from app.services.test_points import task_dimensions


class ReviewSnapshotError(ValueError):
    pass


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _load(raw: str, kind: type) -> Any:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        raise ReviewSnapshotError("评审来源中的 JSON 数据不合法") from None
    if not isinstance(value, kind):
        raise ReviewSnapshotError("评审来源中的数据结构不合法")
    return value


@dataclass(frozen=True)
class ReviewInput:
    manifest: dict[str, Any]
    documents: dict[str, bytes]
    source_hash: str
    task_created_at: datetime
    citation_labels: frozenset[str]


def capture_review_input(engine: Engine, task_id: int) -> ReviewInput:
    """Read all source rows in one short SQLite snapshot, then close it."""
    with Session(engine) as session:
        # Python sqlite's legacy transaction mode otherwise does not begin a
        # database transaction for SELECT. An explicit BEGIN pins all reads.
        if engine.dialect.name == "sqlite":
            session.connection().exec_driver_sql("BEGIN")
        return capture_review_rows(session, task_id)


def capture_review_rows(
    session: Session, task_id: int, *,
    review_policy: dict[str, Any] | None = None,
    review_rule_content: bytes | None = None,
) -> ReviewInput:
    task = session.get(GenerationTask, task_id)
    if task is None:
        raise ReviewSnapshotError("评审任务不存在")
    requirement = session.get(Requirement, task.requirement_id)
    draft = session.exec(
        select(CaseDraft).where(CaseDraft.task_id == task_id)
        .order_by(col(CaseDraft.version).desc(), col(CaseDraft.id).desc())
    ).first()
    if requirement is None or draft is None:
        raise ReviewSnapshotError("评审需求或草稿不存在")
    sections = split_case_draft(draft.content_md)
    retrieval = session.exec(
        select(TaskRetrievalCheckpoint).where(TaskRetrievalCheckpoint.task_id == task_id)
        .order_by(col(TaskRetrievalCheckpoint.attempt).desc())
    ).first()
    checkpoint = session.exec(
        select(TaskTestPointCheckpoint).where(TaskTestPointCheckpoint.task_id == task_id)
        .order_by(col(TaskTestPointCheckpoint.attempt).desc())
    ).first()
    if any(cp is not None and cp.status != "confirmed" for cp in (retrieval, checkpoint)):
        raise ReviewSnapshotError("评审必须使用已确认的检查点")
    if checkpoint and retrieval and checkpoint.retrieval_checkpoint_id not in (None, retrieval.id):
        raise ReviewSnapshotError("评审检查点版本不一致")

    rows = session.exec(
        select(TaskCitation).where(TaskCitation.task_id == task_id).order_by(TaskCitation.id)
    ).all()
    by_id = {row.id: row for row in rows}
    frozen_citations: dict[int, dict] = {}
    supplemental_text = ""
    if retrieval is not None:
        payload = _load(retrieval.retrieval_json, dict)
        context = payload.get("context")
        if not isinstance(context, dict) or not isinstance(context.get("citations"), list):
            raise ReviewSnapshotError("检索检查点缺少有效的引用快照")
        for item in context["citations"]:
            if not isinstance(item, dict):
                raise ReviewSnapshotError("引用快照结构不合法")
            cid = item.get("task_citation_id")
            if type(cid) is not int or cid in frozen_citations:
                raise ReviewSnapshotError("引用快照标识不合法或重复")
            frozen_citations[cid] = item
        selected = _load(retrieval.selected_citation_ids_json, list)
        if any(type(cid) is not int for cid in selected):
            raise ReviewSnapshotError("已确认的引用标识不合法")
        selected_ids = list(dict.fromkeys(selected))
        if set(selected_ids) - frozen_citations.keys() or set(selected_ids) - by_id.keys():
            raise ReviewSnapshotError("已确认的引用不属于当前任务或已缺失")
        supplemental_text = retrieval.supplemental_text or ""
    else:
        selected_ids = list(by_id)

    links = session.exec(
        select(DraftTestPointLink).where(DraftTestPointLink.draft_id == draft.id)
        .order_by(DraftTestPointLink.id)
    ).all()
    point_query = select(TestPoint).where(TestPoint.task_id == task_id)
    if checkpoint is not None:
        point_query = point_query.where(TestPoint.checkpoint_id == checkpoint.id)
    elif links:
        point_query = point_query.where(TestPoint.id.in_([link.test_point_id for link in links]))
    points = session.exec(point_query.order_by(TestPoint.sort_order, TestPoint.id)).all()
    if any(link.test_point_id not in {p.id for p in points} for link in links):
        raise ReviewSnapshotError("草稿与测试点检查点的关联不一致")
    case_keys = [section["case_key"] for section in sections]
    point_data = []
    aliases = []
    all_labels: set[str] = {"[REQ]"}
    for point in points:
        citation_ids = list(session.exec(
            select(TestPointCitation.citation_id)
            .where(TestPointCitation.test_point_id == point.id)
            .order_by(TestPointCitation.citation_id)
        ).all())
        if set(citation_ids) - by_id.keys():
            raise ReviewSnapshotError("测试点关联的引用不属于当前任务")
        bound_cases = [link.case_key for link in links if link.test_point_id == point.id]
        bound_cases += [s["case_key"] for s in sections if point.stable_key.upper() in s.get("test_point_keys", [])]
        bound_cases = list(dict.fromkeys(bound_cases))
        point_data.append({
            "id": point.id, "stable_key": point.stable_key, "title": point.title,
            "verification_goal": point.verification_goal, "dimension": point.dimension,
            "priority": point.priority, "is_selected": point.is_selected,
            "is_excluded": point.is_excluded, "citation_ids": citation_ids,
            "case_keys": bound_cases,
        })
        # Generation enumerates external citations anew for EACH test point.
        # Preserve that scope: [E1] can denote a different row in another case.
        mapping = {}
        external_index = 0
        for cid in sorted(citation_ids or selected_ids):
            row = by_id[cid]
            if row.citation_type == "external":
                external_index += 1
                label = f"[E{external_index}]"
            else:
                label = f"[{row.citation_type}]"
            mapping[label] = cid
            all_labels.add(label)
        aliases.append({"test_point_key": point.stable_key, "case_keys": bound_cases, "labels": mapping})

    evidence = []
    counters: dict[str, int] = {}
    for cid in selected_ids:
        row = by_id[cid]
        frozen = frozen_citations.get(cid, {})
        kind = row.citation_type
        counters[kind] = counters.get(kind, 0) + 1
        fallback = f"[E{counters[kind]}]" if kind == "external" else (
            f"[S{counters[kind]}]" if kind == "source" else f"[{counters[kind]}]"
        )
        label = frozen.get("label") or fallback
        all_labels.add(label)
        evidence.append({
            "id": cid, "label": label, "citation_type": kind,
            "title": frozen.get("title", row.title), "path": frozen.get("path", row.path),
            "heading_path": frozen.get("heading_path", row.heading_path),
            "content": frozen.get("content_excerpt") or frozen.get("snippet") or row.content_excerpt or row.snippet,
            "clause_ids": frozen.get("clause_ids", _load(row.clause_ids_json or "[]", list)),
            "anchor_clause": frozen.get("anchor_clause", row.anchor_clause),
        })
    if review_rule_content is None:
        rule = _resolve_prompt_by_type(session, "review")
        rule_content = rule.content.encode("utf-8")
        policy = {"prompt_template_id": rule.id, "version": rule.version,
                  "content_sha256": sha256(rule_content),
                  "final_score_threshold": config.FINAL_SCORE_THRESHOLD}
    else:
        # Completion checks source identity, not today's prompt selection.
        # Disabling/changing an engine prompt cannot invalidate a captured policy.
        rule_content = review_rule_content
        policy = dict(review_policy or {})
    documents = {
        "requirement.json": json_bytes({
            "id": requirement.id, "title": requirement.title, "description": requirement.description,
            "focus_tags": _load(requirement.focus_tags_json or "[]", list),
        }),
        "test_points.json": json_bytes({"points": point_data}),
        "citations.json": json_bytes({
            "citations": evidence, "supplemental_text": supplemental_text,
            "per_test_point_aliases": aliases,
        }),
        "draft.md": draft.content_md.encode("utf-8"),
        "review_rules.md": rule_content,
    }
    bindings = {
        "task_id": task.id, "project_id": task.project_id, "requirement_id": requirement.id,
        "task_created_at": task.created_at.isoformat(),
        "draft": {"id": draft.id, "version": draft.version, "content_sha256": sha256(documents["draft.md"])},
        "checkpoints": {
            "retrieval": {"id": retrieval.id, "version": retrieval.version} if retrieval else None,
            "test_points": {"id": checkpoint.id, "version": checkpoint.version} if checkpoint else None,
        },
    }
    scope = {
        "test_dimensions": task_dimensions(task), "generation_granularity": task.generation_granularity,
        "test_point_count": len(points),
        "selected_test_point_count": sum(p.is_selected and not p.is_excluded for p in points),
        "case_keys": case_keys, "case_count": len(case_keys),
    }
    source_hash = sha256(json_bytes({
        "bindings": bindings, "scope": scope,
        "files": {name: sha256(body) for name, body in documents.items() if name != "review_rules.md"},
    }))
    history = session.exec(
        select(ReviewResult).where(ReviewResult.task_id == task_id).order_by(col(ReviewResult.id).desc())
    ).first()
    if history:
        documents["review_history.json"] = json_bytes({
            "review_id": history.id, "draft_id": history.draft_id,
            "result": _load(history.payload_json, dict),
        })
    materials = [
        {"name": name.split(".")[0], "filename": name, "size_bytes": len(body), "sha256": sha256(body)}
        for name, body in sorted(documents.items())
    ]
    stable = {"bindings": bindings, "scope": scope, "review_policy": policy, "materials": materials}
    manifest = {
        "schema_version": "review-input.v1", **bindings, "scope": scope,
        "review_policy": policy, "input_hash": sha256(json_bytes(stable)), "materials": materials,
        "compatibility": {"legacy_without_checkpoint": retrieval is None or checkpoint is None},
    }
    return ReviewInput(manifest, documents, source_hash, task.created_at, frozenset(all_labels))


def review_run_dir(run_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ReviewSnapshotError("评审执行标识不合法")
    data_root = Path(config.DATA_DIR).resolve()
    base = data_root / "agent-review"
    if base.is_symlink():
        raise ReviewSnapshotError("评审快照目录不合法")
    root = base.resolve()
    if not root.is_relative_to(data_root) or root == data_root:
        raise ReviewSnapshotError("评审快照目录不合法")
    candidate = root / run_id
    target = candidate.resolve()
    if candidate.is_symlink() or target.parent != root or target.name != run_id:
        raise ReviewSnapshotError("评审快照目录不合法")
    return target


def publish_snapshot(data: ReviewInput, run_id: str) -> Path:
    root = review_run_dir(run_id)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / "inputs"
    if target.exists() or target.is_symlink():
        raise ReviewSnapshotError("评审输入快照已经存在")
    manifest = {**data.manifest, "review_run_id": run_id}
    documents = {**data.documents, "manifest.json": json_bytes(manifest)}
    if sum(map(len, documents.values())) > config.MAX_UPLOAD_BYTES:
        raise ReviewSnapshotError("评审材料总大小超过上传限制")
    staging = Path(tempfile.mkdtemp(prefix="preparing-", dir=root))
    try:
        for name, content in documents.items():
            with (staging / name).open("xb") as handle:
                handle.write(content)
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target
