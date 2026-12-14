"""Batch traceability and summary aggregation for DeliveryVersion and Requirement."""

from __future__ import annotations

import json
from collections.abc import Sequence

from pydantic import ValidationError
from sqlalchemy import and_, func
from sqlmodel import Session, col, select

from app.models.entities import (
    CaseDraft,
    DeliveryVersion,
    ExampleVariant,
    GenerationTask,
    PlatformArtifact,
    PlatformProfile,
    PlatformRenderRun,
    Requirement,
    ReviewResult,
    TestCase,
)
from app.schemas.requirements import (
    CaseTraceItemOut,
    ExternalLinkItem,
    PlatformArtifactTraceItemOut,
    PlatformRenderTraceItemOut,
    RequirementCitationItem,
    RequirementOut,
    RequirementSourceBlocks,
    RequirementWorkflowOut,
    RequirementWorkflowSummary,
    TaskTraceItemOut,
)
from app.schemas.versions import (
    VersionOut,
    VersionSummaryCounts,
    VersionWorkflowOut,
)
from app.services.projects import project_space_ids

_RUNNING_TASK_STATUSES = frozenset(
    {
        "retrieving",
        "generating_test_points",
        "generating",
        "reviewing",
        "optimizing",
        "regenerating",
    }
)
_IN_PROGRESS_STAGE_STATUSES = _RUNNING_TASK_STATUSES | frozenset(
    {
        "awaiting_confirmation",
        "awaiting_test_point_confirmation",
    }
)
_GENERATED_STAGE_STATUSES = frozenset({"generated", "reviewed", "finalized"})


def parse_links_json(raw: str | None) -> list[ExternalLinkItem]:
    """Safely parse a JSON array of external links, skipping malformed items."""
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(payload, list):
        return []
    items: list[ExternalLinkItem] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        try:
            items.append(ExternalLinkItem.model_validate(entry))
        except ValidationError:
            continue
    return items


def dump_links_json(links: Sequence[ExternalLinkItem] | None) -> str:
    """Serialize validated ExternalLinkItem objects to JSON."""
    if not links:
        return "[]"
    return json.dumps([item.model_dump() for item in links], ensure_ascii=False)


def _tags_list(row: Requirement) -> list[str]:
    try:
        tags = json.loads(row.focus_tags_json or "[]")
    except json.JSONDecodeError:
        tags = []
    if not isinstance(tags, list):
        return []
    return [str(t) for t in tags]


def parse_str_list_json(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [str(item) for item in data if item is not None]


def parse_dict_json(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def parse_citations_json(raw: str | None) -> list[RequirementCitationItem]:
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(payload, list):
        return []
    items: list[RequirementCitationItem] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        try:
            items.append(RequirementCitationItem.model_validate(entry))
        except ValidationError:
            continue
    return items


def parse_source_blocks_json(raw: str | None) -> RequirementSourceBlocks:
    if not raw:
        return RequirementSourceBlocks()
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return RequirementSourceBlocks()
    if not isinstance(payload, dict):
        return RequirementSourceBlocks()
    try:
        return RequirementSourceBlocks.model_validate(payload)
    except ValidationError:
        return RequirementSourceBlocks()


def dump_source_blocks_json(blocks: RequirementSourceBlocks | None) -> str:
    if blocks is None:
        return "{}"
    return json.dumps(blocks.model_dump(), ensure_ascii=False)


def build_requirement_out(
    row: Requirement,
    *,
    version_name: str | None = None,
    workflow_summary: RequirementWorkflowSummary | None = None,
) -> RequirementOut:
    return RequirementOut(
        id=int(row.id or 0),
        project_id=row.project_id,
        version_id=row.version_id,
        version_name=version_name,
        external_key=getattr(row, "external_key", None),
        title=row.title,
        description=row.description,
        focus_tags=_tags_list(row),
        source_filename=row.source_filename,
        requirement_type=getattr(row, "requirement_type", None) or "feature",
        status=getattr(row, "status", None) or "active",
        change_class=getattr(row, "change_class", None),
        confidence=getattr(row, "confidence", None),
        evidence_mode=getattr(row, "evidence_mode", None),
        citations=parse_citations_json(getattr(row, "citations_json", "[]")),
        gaps=parse_str_list_json(getattr(row, "gaps_json", "[]")),
        manual_edited_fields=parse_str_list_json(getattr(row, "manual_edited_fields_json", "[]")),
        extra=parse_dict_json(getattr(row, "extra_json", "{}")),
        source_blocks=parse_source_blocks_json(getattr(row, "source_blocks_json", "{}")),
        requirement_links=parse_links_json(getattr(row, "requirement_links_json", "[]")),
        defect_links=parse_links_json(getattr(row, "defect_links_json", "[]")),
        archived_at=getattr(row, "archived_at", None),
        created_at=row.created_at,
        updated_at=row.updated_at,
        workflow_summary=workflow_summary,
    )


def build_version_out(
    row: DeliveryVersion,
    *,
    summary: VersionSummaryCounts | None = None,
) -> VersionOut:
    return VersionOut(
        id=int(row.id or 0),
        project_id=int(row.project_id),
        name=row.name,
        description=row.description or "",
        status=row.status or "planning",
        target_date=row.target_date,
        external_key=getattr(row, "external_key", None),
        source=getattr(row, "source", None) or "manual",
        artifact_url=getattr(row, "artifact_url", None),
        monitor_delivery_id=getattr(row, "monitor_delivery_id", None),
        requirement_links=parse_links_json(row.requirement_links_json),
        defect_links=parse_links_json(row.defect_links_json),
        released_at=row.released_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        summary=summary if summary is not None else VersionSummaryCounts(),
    )


def _extract_semantic_case_ids(snapshot_json: str | None) -> set[int]:
    if not snapshot_json:
        return set()
    try:
        manifest = json.loads(snapshot_json)
    except (json.JSONDecodeError, TypeError):
        return set()
    if not isinstance(manifest, dict):
        return set()
    refs = manifest.get("semantic_case_refs")
    if not isinstance(refs, list):
        return set()
    ids: set[int] = set()
    for item in refs:
        if isinstance(item, dict):
            raw_id = item.get("id")
            if isinstance(raw_id, int) and raw_id > 0:
                ids.add(raw_id)
            elif isinstance(raw_id, str) and raw_id.isdigit() and int(raw_id) > 0:
                ids.add(int(raw_id))
    return ids


def _load_matched_platform_runs(
    session: Session,
    project_id: int | None,
    target_case_ids: set[int],
) -> tuple[list[tuple[PlatformRenderRun, list[int]]], dict[int, list[PlatformArtifactTraceItemOut]]]:
    """Find PlatformRenderRuns referencing any case in target_case_ids and their artifact metadata."""
    if not target_case_ids:
        return [], {}

    stmt = select(PlatformRenderRun)
    if project_id is not None:
        try:
            space_ids = project_space_ids(session, project_id)
        except ValueError:
            space_ids = []
        if not space_ids:
            return [], {}
        stmt = stmt.where(PlatformRenderRun.wiki_space_id.in_(space_ids))

    runs = list(session.exec(stmt.order_by(col(PlatformRenderRun.id).desc())).all())
    matched: list[tuple[PlatformRenderRun, list[int]]] = []
    matched_run_ids: list[int] = []
    for run in runs:
        if run.id is None:
            continue
        ref_ids = _extract_semantic_case_ids(run.input_snapshot_json)
        overlap = sorted(ref_ids & target_case_ids)
        if overlap:
            matched.append((run, overlap))
            matched_run_ids.append(int(run.id))

    if not matched_run_ids:
        return [], {}

    # Select only metadata columns — never load PlatformArtifact.content here.
    artifact_rows = session.exec(
        select(
            PlatformArtifact.id,
            PlatformArtifact.run_id,
            PlatformArtifact.kind,
            PlatformArtifact.filename,
            PlatformArtifact.media_type,
            PlatformArtifact.content_hash,
            PlatformArtifact.created_at,
        )
        .where(PlatformArtifact.run_id.in_(matched_run_ids))
        .order_by(col(PlatformArtifact.id).asc())
    ).all()

    artifacts_by_run: dict[int, list[PlatformArtifactTraceItemOut]] = {}
    for aid, run_id, kind, filename, media_type, content_hash, created_at in artifact_rows:
        if aid is None:
            continue
        artifacts_by_run.setdefault(int(run_id), []).append(
            PlatformArtifactTraceItemOut(
                id=int(aid),
                run_id=int(run_id),
                kind=str(kind or ""),
                filename=str(filename or ""),
                media_type=str(media_type or "text/plain"),
                content_hash=str(content_hash or ""),
                created_at=created_at,
            )
        )
    return matched, artifacts_by_run


def _compute_requirement_stage(
    *,
    task_count: int,
    running_task_count: int,
    latest_task_status: str | None,
    has_generated_task: bool,
    active_case_count: int,
    platform_render_count: int,
    platform_artifact_count: int,
) -> str:
    if platform_render_count > 0 or platform_artifact_count > 0:
        return "rendered"
    if active_case_count > 0:
        return "cased"
    if running_task_count > 0 or latest_task_status in _IN_PROGRESS_STAGE_STATUSES:
        return "generating"
    if task_count > 0 and (
        latest_task_status in _GENERATED_STAGE_STATUSES or has_generated_task
    ):
        return "generated"
    return "requirement"


def build_requirement_summaries(
    session: Session,
    project_id: int | None,
    requirement_ids: Sequence[int],
) -> dict[int, RequirementWorkflowSummary]:
    """Batch-compute workflow summaries for a set of requirements (no N+1 queries)."""
    req_ids = list(dict.fromkeys(int(rid) for rid in requirement_ids if rid is not None))
    if not req_ids:
        return {}

    # 1. Tasks per requirement
    tasks = list(
        session.exec(
            select(GenerationTask)
            .where(GenerationTask.requirement_id.in_(req_ids))
            .order_by(col(GenerationTask.id).desc())
        ).all()
    )
    tasks_by_req: dict[int, list[GenerationTask]] = {}
    latest_task_ids: list[int] = []
    for task in tasks:
        rid = int(task.requirement_id)
        bucket = tasks_by_req.setdefault(rid, [])
        if not bucket and task.id is not None:
            latest_task_ids.append(int(task.id))
        bucket.append(task)

    # 2. Latest review score per latest task
    latest_review_score_by_task: dict[int, int] = {}
    if latest_task_ids:
        review_subq = (
            select(
                ReviewResult.task_id,
                func.max(ReviewResult.id).label("max_id"),
            )
            .where(ReviewResult.task_id.in_(latest_task_ids))
            .group_by(ReviewResult.task_id)
            .subquery()
        )
        for task_id, score in session.exec(
            select(ReviewResult.task_id, ReviewResult.score).join(
                review_subq, ReviewResult.id == review_subq.c.max_id
            )
        ).all():
            latest_review_score_by_task[int(task_id)] = int(score)

    # 3. Cases per requirement
    case_rows = list(
        session.exec(
            select(TestCase.id, TestCase.requirement_id, TestCase.status).where(
                TestCase.requirement_id.in_(req_ids)
            )
        ).all()
    )
    active_case_counts: dict[int, int] = {}
    archived_case_counts: dict[int, int] = {}
    case_to_req: dict[int, int] = {}
    for cid, rid, status in case_rows:
        if cid is None:
            continue
        rid_int = int(rid)
        case_to_req[int(cid)] = rid_int
        if status == "archived":
            archived_case_counts[rid_int] = archived_case_counts.get(rid_int, 0) + 1
        else:
            active_case_counts[rid_int] = active_case_counts.get(rid_int, 0) + 1

    # 4. Matched platform renders & artifacts
    matched_runs, artifacts_by_run = _load_matched_platform_runs(
        session, project_id, set(case_to_req.keys())
    )
    render_ids_by_req: dict[int, set[int]] = {}
    artifact_ids_by_req: dict[int, set[int]] = {}
    for run, matched_case_ids in matched_runs:
        run_id = int(run.id or 0)
        run_artifacts = artifacts_by_run.get(run_id, [])
        touched_reqs = {case_to_req[cid] for cid in matched_case_ids if cid in case_to_req}
        for rid in touched_reqs:
            render_ids_by_req.setdefault(rid, set()).add(run_id)
            art_set = artifact_ids_by_req.setdefault(rid, set())
            for art in run_artifacts:
                art_set.add(art.id)

    summaries: dict[int, RequirementWorkflowSummary] = {}
    for rid in req_ids:
        req_tasks = tasks_by_req.get(rid, [])
        latest_task = req_tasks[0] if req_tasks else None
        latest_tid = int(latest_task.id) if latest_task and latest_task.id is not None else None
        latest_status = latest_task.status if latest_task else None
        running_count = sum(1 for t in req_tasks if t.status in _RUNNING_TASK_STATUSES)
        has_generated = any(t.status in _GENERATED_STAGE_STATUSES for t in req_tasks)
        active_cases = active_case_counts.get(rid, 0)
        archived_cases = archived_case_counts.get(rid, 0)
        render_count = len(render_ids_by_req.get(rid, set()))
        artifact_count = len(artifact_ids_by_req.get(rid, set()))
        stage = _compute_requirement_stage(
            task_count=len(req_tasks),
            running_task_count=running_count,
            latest_task_status=latest_status,
            has_generated_task=has_generated,
            active_case_count=active_cases,
            platform_render_count=render_count,
            platform_artifact_count=artifact_count,
        )
        summaries[rid] = RequirementWorkflowSummary(
            task_count=len(req_tasks),
            running_task_count=running_count,
            latest_task_id=latest_tid,
            latest_task_status=latest_status,
            latest_review_score=(
                latest_review_score_by_task.get(latest_tid)
                if latest_tid is not None
                else None
            ),
            active_case_count=active_cases,
            archived_case_count=archived_cases,
            platform_render_count=render_count,
            platform_artifact_count=artifact_count,
            stage=stage,
        )
    return summaries


def build_version_summaries(
    session: Session,
    project_id: int | None,
    version_ids: Sequence[int],
) -> dict[int, VersionSummaryCounts]:
    """Batch-compute delivery version summary counts without N+1 queries."""
    v_ids = list(dict.fromkeys(int(vid) for vid in version_ids if vid is not None))
    if not v_ids:
        return {}

    req_stmt = select(Requirement).where(Requirement.version_id.in_(v_ids))
    if project_id is not None:
        req_stmt = req_stmt.where(Requirement.project_id == project_id)
    requirements = list(session.exec(req_stmt).all())

    req_ids = [int(r.id) for r in requirements if r.id is not None]
    req_to_version: dict[int, int] = {
        int(r.id): int(r.version_id)
        for r in requirements
        if r.id is not None and r.version_id is not None
    }

    req_counts: dict[int, int] = {}
    feature_counts: dict[int, int] = {}
    bugfix_counts: dict[int, int] = {}
    for req in requirements:
        if req.version_id is None:
            continue
        vid = int(req.version_id)
        req_counts[vid] = req_counts.get(vid, 0) + 1
        if (getattr(req, "requirement_type", None) or "feature") == "bugfix":
            bugfix_counts[vid] = bugfix_counts.get(vid, 0) + 1
        else:
            feature_counts[vid] = feature_counts.get(vid, 0) + 1

    task_counts: dict[int, int] = {}
    running_task_counts: dict[int, int] = {}
    finalized_task_counts: dict[int, int] = {}
    if req_ids:
        for req_id, status, finalized_draft_id in session.exec(
            select(
                GenerationTask.requirement_id,
                GenerationTask.status,
                GenerationTask.finalized_draft_id,
            ).where(GenerationTask.requirement_id.in_(req_ids))
        ).all():
            vid = req_to_version.get(int(req_id))
            if vid is None:
                continue
            task_counts[vid] = task_counts.get(vid, 0) + 1
            if status in _RUNNING_TASK_STATUSES:
                running_task_counts[vid] = running_task_counts.get(vid, 0) + 1
            if status == "finalized" or finalized_draft_id is not None:
                finalized_task_counts[vid] = finalized_task_counts.get(vid, 0) + 1

    active_case_counts: dict[int, int] = {}
    p0_counts: dict[int, int] = {}
    p1_counts: dict[int, int] = {}
    p2_counts: dict[int, int] = {}
    covered_reqs_by_version: dict[int, set[int]] = {}
    case_to_version: dict[int, int] = {}
    if req_ids:
        for cid, req_id, status, priority in session.exec(
            select(
                TestCase.id,
                TestCase.requirement_id,
                TestCase.status,
                TestCase.priority,
            ).where(TestCase.requirement_id.in_(req_ids))
        ).all():
            if cid is None:
                continue
            vid = req_to_version.get(int(req_id))
            if vid is None:
                continue
            case_to_version[int(cid)] = vid
            if status != "archived":
                active_case_counts[vid] = active_case_counts.get(vid, 0) + 1
                covered_reqs_by_version.setdefault(vid, set()).add(int(req_id))
                prio = str(priority or "P1").strip().upper()
                if prio == "P0":
                    p0_counts[vid] = p0_counts.get(vid, 0) + 1
                elif prio == "P2":
                    p2_counts[vid] = p2_counts.get(vid, 0) + 1
                else:
                    p1_counts[vid] = p1_counts.get(vid, 0) + 1

    matched_runs, artifacts_by_run = _load_matched_platform_runs(
        session, project_id, set(case_to_version.keys())
    )
    render_ids_by_version: dict[int, set[int]] = {}
    artifact_ids_by_version: dict[int, set[int]] = {}
    for run, matched_case_ids in matched_runs:
        run_id = int(run.id or 0)
        run_artifacts = artifacts_by_run.get(run_id, [])
        touched_versions = {
            case_to_version[cid] for cid in matched_case_ids if cid in case_to_version
        }
        for vid in touched_versions:
            render_ids_by_version.setdefault(vid, set()).add(run_id)
            art_set = artifact_ids_by_version.setdefault(vid, set())
            for art in run_artifacts:
                art_set.add(art.id)

    return {
        vid: VersionSummaryCounts(
            requirement_count=req_counts.get(vid, 0),
            feature_count=feature_counts.get(vid, 0),
            bugfix_count=bugfix_counts.get(vid, 0),
            covered_requirement_count=len(covered_reqs_by_version.get(vid, set())),
            task_count=task_counts.get(vid, 0),
            running_task_count=running_task_counts.get(vid, 0),
            finalized_task_count=finalized_task_counts.get(vid, 0),
            active_case_count=active_case_counts.get(vid, 0),
            p0_case_count=p0_counts.get(vid, 0),
            p1_case_count=p1_counts.get(vid, 0),
            p2_case_count=p2_counts.get(vid, 0),
            platform_render_count=len(render_ids_by_version.get(vid, set())),
            platform_artifact_count=len(artifact_ids_by_version.get(vid, set())),
        )
        for vid in v_ids
    }


def _build_task_trace_items(
    session: Session,
    tasks: Sequence[GenerationTask],
) -> list[TaskTraceItemOut]:
    if not tasks:
        return []
    task_ids = [int(t.id) for t in tasks if t.id is not None]

    latest_draft_version_by_task: dict[int, int] = {}
    if task_ids:
        for tid, max_ver in session.exec(
            select(CaseDraft.task_id, func.max(CaseDraft.version))
            .where(CaseDraft.task_id.in_(task_ids))
            .group_by(CaseDraft.task_id)
        ).all():
            if max_ver is not None:
                latest_draft_version_by_task[int(tid)] = int(max_ver)

    latest_review_by_task: dict[int, tuple[int, str]] = {}
    if task_ids:
        review_subq = (
            select(
                ReviewResult.task_id,
                func.max(ReviewResult.id).label("max_id"),
            )
            .where(ReviewResult.task_id.in_(task_ids))
            .group_by(ReviewResult.task_id)
            .subquery()
        )
        for tid, score, verdict in session.exec(
            select(ReviewResult.task_id, ReviewResult.score, ReviewResult.verdict).join(
                review_subq, ReviewResult.id == review_subq.c.max_id
            )
        ).all():
            latest_review_by_task[int(tid)] = (int(score), str(verdict or ""))

    items: list[TaskTraceItemOut] = []
    for task in tasks:
        tid = int(task.id or 0)
        rev = latest_review_by_task.get(tid)
        items.append(
            TaskTraceItemOut(
                id=tid,
                requirement_id=int(task.requirement_id),
                status=task.status,
                latest_draft_version=latest_draft_version_by_task.get(tid),
                latest_review_score=rev[0] if rev is not None else None,
                latest_review_verdict=rev[1] if rev is not None else None,
                finalized_draft_id=task.finalized_draft_id,
                finalized_at=task.finalized_at,
                created_at=task.created_at,
                updated_at=task.updated_at,
            )
        )
    return items


def _build_case_trace_items(cases: Sequence[TestCase]) -> list[CaseTraceItemOut]:
    return [
        CaseTraceItemOut(
            id=int(row.id or 0),
            requirement_id=int(row.requirement_id),
            case_key=row.case_key,
            title=row.title,
            priority=getattr(row, "priority", None) or "P1",
            status=row.status,
            source_type="pipeline" if row.source_task_id is not None else "agent_or_manual",
            source_task_id=row.source_task_id,
            updated_at=row.updated_at,
        )
        for row in cases
    ]


def _build_platform_trace_items(
    session: Session,
    matched_runs: list[tuple[PlatformRenderRun, list[int]]],
    artifacts_by_run: dict[int, list[PlatformArtifactTraceItemOut]],
) -> tuple[list[PlatformRenderTraceItemOut], list[PlatformArtifactTraceItemOut]]:
    if not matched_runs:
        return [], []

    platform_ids = list({int(run.platform_id) for run, _ in matched_runs})
    variant_ids = list({int(run.variant_id) for run, _ in matched_runs})
    platform_names = {
        int(pid): str(name or "")
        for pid, name in session.exec(
            select(PlatformProfile.id, PlatformProfile.name).where(
                PlatformProfile.id.in_(platform_ids)
            )
        ).all()
        if pid is not None
    }
    variant_names = {
        int(vid): str(name or "")
        for vid, name in session.exec(
            select(ExampleVariant.id, ExampleVariant.name).where(
                ExampleVariant.id.in_(variant_ids)
            )
        ).all()
        if vid is not None
    }

    render_items: list[PlatformRenderTraceItemOut] = []
    all_artifacts: list[PlatformArtifactTraceItemOut] = []
    for run, matched_case_ids in matched_runs:
        run_id = int(run.id or 0)
        run_artifacts = artifacts_by_run.get(run_id, [])
        render_items.append(
            PlatformRenderTraceItemOut(
                id=run_id,
                wiki_space_id=int(run.wiki_space_id),
                platform_id=int(run.platform_id),
                platform_name=platform_names.get(int(run.platform_id), ""),
                variant_id=int(run.variant_id),
                variant_name=variant_names.get(int(run.variant_id), ""),
                status=run.status,
                matched_case_ids=matched_case_ids,
                artifact_count=len(run_artifacts),
                created_at=run.created_at,
                updated_at=run.updated_at,
            )
        )
        all_artifacts.extend(run_artifacts)
    return render_items, all_artifacts


def get_requirement_workflow(
    session: Session,
    project_id: int | None,
    requirement: Requirement,
) -> RequirementWorkflowOut:
    req_id = int(requirement.id or 0)
    version = (
        session.get(DeliveryVersion, requirement.version_id)
        if requirement.version_id is not None
        else None
    )
    summaries = build_requirement_summaries(session, project_id, [req_id])
    summary = summaries.get(req_id, RequirementWorkflowSummary())
    req_out = build_requirement_out(
        requirement,
        version_name=version.name if version is not None else None,
        workflow_summary=summary,
    )

    tasks = list(
        session.exec(
            select(GenerationTask)
            .where(GenerationTask.requirement_id == req_id)
            .order_by(col(GenerationTask.id).desc())
        ).all()
    )
    cases = list(
        session.exec(
            select(TestCase)
            .where(TestCase.requirement_id == req_id)
            .order_by(col(TestCase.case_key).asc(), col(TestCase.id).asc())
        ).all()
    )
    case_ids = {int(c.id) for c in cases if c.id is not None}
    matched_runs, artifacts_by_run = _load_matched_platform_runs(session, project_id, case_ids)
    render_items, artifact_items = _build_platform_trace_items(
        session, matched_runs, artifacts_by_run
    )

    return RequirementWorkflowOut(
        requirement=req_out,
        summary=summary,
        tasks=_build_task_trace_items(session, tasks),
        cases=_build_case_trace_items(cases),
        platform_renders=render_items,
        platform_artifacts=artifact_items,
    )


def get_version_workflow(
    session: Session,
    project_id: int | None,
    version: DeliveryVersion,
) -> VersionWorkflowOut:
    vid = int(version.id or 0)
    summaries = build_version_summaries(session, project_id, [vid])
    version_out = build_version_out(version, summary=summaries.get(vid, VersionSummaryCounts()))

    req_stmt = select(Requirement).where(Requirement.version_id == vid)
    if project_id is not None:
        req_stmt = req_stmt.where(Requirement.project_id == project_id)
    requirements = list(session.exec(req_stmt.order_by(col(Requirement.id).desc())).all())
    req_ids = [int(r.id) for r in requirements if r.id is not None]
    req_summaries = build_requirement_summaries(session, project_id, req_ids)
    req_outs = [
        build_requirement_out(
            r,
            version_name=version.name,
            workflow_summary=req_summaries.get(int(r.id or 0)),
        )
        for r in requirements
    ]

    tasks = (
        list(
            session.exec(
                select(GenerationTask)
                .where(GenerationTask.requirement_id.in_(req_ids))
                .order_by(col(GenerationTask.id).desc())
            ).all()
        )
        if req_ids
        else []
    )
    cases = (
        list(
            session.exec(
                select(TestCase)
                .where(TestCase.requirement_id.in_(req_ids))
                .order_by(
                    col(TestCase.requirement_id).asc(),
                    col(TestCase.case_key).asc(),
                    col(TestCase.id).asc(),
                )
            ).all()
        )
        if req_ids
        else []
    )
    case_ids = {int(c.id) for c in cases if c.id is not None}
    matched_runs, artifacts_by_run = _load_matched_platform_runs(session, project_id, case_ids)
    render_items, artifact_items = _build_platform_trace_items(
        session, matched_runs, artifacts_by_run
    )

    return VersionWorkflowOut(
        version=version_out,
        requirements=req_outs,
        tasks=_build_task_trace_items(session, tasks),
        cases=_build_case_trace_items(cases),
        platform_renders=render_items,
        platform_artifacts=artifact_items,
    )
