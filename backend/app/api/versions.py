"""Delivery version management and version-level workflow traceability API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.api.cases import _export_response, _markdown_export, _operator
from app.db import get_session
from app.models.entities import (
    DeliveryVersion,
    Project,
    Requirement,
    RequirementBaseline,
    TestCase,
)
from app.schemas.versions import (
    BatchUpsertItemResultOut,
    BatchUpsertRequirementItemIn,
    VersionBatchUpsertIn,
    VersionBatchUpsertOut,
    VersionBindRequirementsIn,
    VersionCreate,
    VersionDeleteOut,
    VersionOut,
    VersionUpdate,
    VersionWorkflowOut,
)
from app.services.case_management import append_case_log, stable_cases
from app.services.delivery_trace import (
    build_version_out,
    build_version_summaries,
    dump_links_json,
    get_version_workflow,
    parse_str_list_json,
)
from app.services.projects import request_project_id, require_request_project

router = APIRouter(prefix="/api/versions", tags=["versions"])

_VALID_VERSION_STATUSES = frozenset(
    {"planning", "in_progress", "testing", "released", "archived"}
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _resolve_project_id(
    request: Request,
    session: Session,
    project_id: int | None = None,
    *,
    required_for_write: bool = False,
) -> int | None:
    current_pid = request_project_id(request)
    target_pid = project_id or current_pid
    if target_pid is not None:
        require_request_project(request, target_pid)
        project = session.get(Project, target_pid)
        if project is None or project.status != "active":
            raise HTTPException(status_code=422, detail="Project not found or inactive")
        return int(target_pid)
    if not required_for_write:
        return None
    default_project = session.exec(
        select(Project).where(Project.slug == "default", Project.status == "active")
    ).first()
    if default_project is None:
        default_project = session.exec(
            select(Project).where(Project.status == "active").order_by(col(Project.id).asc())
        ).first()
    if default_project is None or default_project.id is None:
        raise HTTPException(status_code=422, detail="No active project available")
    return int(default_project.id)


def _get_version(
    session: Session,
    version_id: int,
    project_id: int | None = None,
) -> DeliveryVersion:
    row = session.get(DeliveryVersion, version_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Version not found")
    if project_id is not None and row.project_id != project_id:
        raise HTTPException(status_code=404, detail="Version not found in project")
    return row


def _check_duplicate_name(
    session: Session,
    project_id: int,
    name: str,
    *,
    exclude_id: int | None = None,
) -> None:
    stmt = select(DeliveryVersion.id).where(
        DeliveryVersion.project_id == project_id,
        func.lower(func.trim(DeliveryVersion.name)) == name.strip().casefold(),
    )
    if exclude_id is not None:
        stmt = stmt.where(DeliveryVersion.id != exclude_id)
    if session.exec(stmt).first() is not None:
        raise HTTPException(status_code=409, detail="同项目下已存在同名版本")


def _validate_bindable_requirements(
    session: Session,
    project_id: int,
    requirement_ids: list[int],
) -> list[Requirement]:
    if not requirement_ids:
        return []
    rows = list(
        session.exec(select(Requirement).where(Requirement.id.in_(requirement_ids))).all()
    )
    by_id = {int(r.id): r for r in rows if r.id is not None}
    missing = [str(rid) for rid in requirement_ids if rid not in by_id]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"Requirement not found: {', '.join(missing)}",
        )
    wrong_project = [
        str(rid)
        for rid in requirement_ids
        if by_id[rid].project_id is not None and by_id[rid].project_id != project_id
    ]
    if wrong_project:
        raise HTTPException(
            status_code=422,
            detail=f"Requirement belongs to another project: {', '.join(wrong_project)}",
        )
    return [by_id[rid] for rid in requirement_ids]


@router.get("", response_model=List[VersionOut])
def list_versions(
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    status_filter: str | None = Query(default=None, alias="status"),
    external_key: str | None = Query(default=None, max_length=160),
    name: str | None = Query(default=None, max_length=120),
    keyword: str | None = Query(default=None, max_length=200),
    include_archived: bool = Query(default=False),
    session: Session = Depends(get_session),
) -> list[VersionOut]:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    if status_filter not in {None, ""} and status_filter not in _VALID_VERSION_STATUSES:
        raise HTTPException(status_code=422, detail="Unsupported version status")

    stmt = select(DeliveryVersion)
    if resolved_pid is not None:
        stmt = stmt.where(DeliveryVersion.project_id == resolved_pid)
    if external_key and external_key.strip():
        stmt = stmt.where(DeliveryVersion.external_key == external_key.strip())
    if name and name.strip():
        stmt = stmt.where(
            func.lower(func.trim(DeliveryVersion.name)) == name.strip().casefold()
        )
    if status_filter:
        stmt = stmt.where(DeliveryVersion.status == status_filter)
    elif not include_archived and not (external_key and external_key.strip()):
        stmt = stmt.where(DeliveryVersion.status != "archived")
    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        stmt = stmt.where(
            or_(
                DeliveryVersion.name.ilike(pattern),
                DeliveryVersion.description.ilike(pattern),
                DeliveryVersion.external_key.ilike(pattern),
            )
        )

    rows = list(session.exec(stmt.order_by(col(DeliveryVersion.id).desc())).all())
    version_ids = [int(r.id) for r in rows if r.id is not None]
    summaries = build_version_summaries(session, resolved_pid, version_ids)
    return [build_version_out(r, summary=summaries.get(int(r.id or 0))) for r in rows]


@router.post("", response_model=VersionOut, status_code=status.HTTP_201_CREATED)
def create_version(
    body: VersionCreate,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=True)
    assert resolved_pid is not None

    if body.external_key:
        existing = session.exec(
            select(DeliveryVersion).where(
                DeliveryVersion.project_id == resolved_pid,
                DeliveryVersion.external_key == body.external_key,
            )
        ).first()
        if existing is not None:
            summaries = build_version_summaries(session, resolved_pid, [int(existing.id or 0)])
            return build_version_out(existing, summary=summaries.get(int(existing.id or 0)))

    _check_duplicate_name(session, resolved_pid, body.name)
    requirements = _validate_bindable_requirements(session, resolved_pid, body.requirement_ids)

    now = _utcnow()
    row = DeliveryVersion(
        project_id=resolved_pid,
        name=body.name,
        description=body.description.strip(),
        status=body.status,
        target_date=body.target_date,
        external_key=body.external_key,
        source=body.source,
        artifact_url=body.artifact_url,
        monitor_delivery_id=body.monitor_delivery_id,
        requirement_links_json=dump_links_json(body.requirement_links),
        defect_links_json=dump_links_json(body.defect_links),
        released_at=now if body.status == "released" else None,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="同项目下已存在同名版本") from exc

    for req in requirements:
        req.project_id = resolved_pid
        req.version_id = row.id
        req.updated_at = now
        session.add(req)

    session.commit()
    session.refresh(row)
    summaries = build_version_summaries(session, resolved_pid, [int(row.id or 0)])
    return build_version_out(row, summary=summaries.get(int(row.id or 0)))


@router.get("/{version_id}", response_model=VersionOut)
def get_version(
    version_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)
    summaries = build_version_summaries(session, row.project_id, [int(row.id or 0)])
    return build_version_out(row, summary=summaries.get(int(row.id or 0)))


@router.patch("/{version_id}", response_model=VersionOut)
def update_version(
    version_id: int,
    body: VersionUpdate,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)
    fields = body.model_fields_set
    now = _utcnow()

    if "name" in fields and body.name is not None:
        if body.name.strip().casefold() != row.name.strip().casefold():
            _check_duplicate_name(session, row.project_id, body.name, exclude_id=row.id)
        row.name = body.name
    if "description" in fields and body.description is not None:
        row.description = body.description.strip()
    if "status" in fields and body.status is not None:
        if body.status == "released" and row.released_at is None:
            row.released_at = now
        row.status = body.status
    if "target_date" in fields:
        row.target_date = body.target_date
    if "external_key" in fields:
        row.external_key = body.external_key
    if "source" in fields and body.source is not None:
        row.source = body.source
    if "artifact_url" in fields:
        row.artifact_url = body.artifact_url
    if "monitor_delivery_id" in fields:
        row.monitor_delivery_id = body.monitor_delivery_id
    if "requirement_links" in fields and body.requirement_links is not None:
        row.requirement_links_json = dump_links_json(body.requirement_links)
    if "defect_links" in fields and body.defect_links is not None:
        row.defect_links_json = dump_links_json(body.defect_links)

    row.updated_at = now
    session.add(row)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="同项目下已存在同名版本") from exc
    session.refresh(row)
    summaries = build_version_summaries(session, row.project_id, [int(row.id or 0)])
    return build_version_out(row, summary=summaries.get(int(row.id or 0)))


@router.delete("/{version_id}", response_model=VersionDeleteOut)
def delete_version(
    version_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionDeleteOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)
    now = _utcnow()

    bound_reqs = list(
        session.exec(select(Requirement).where(Requirement.version_id == version_id)).all()
    )
    for req in bound_reqs:
        req.version_id = None
        req.updated_at = now
        session.add(req)

    session.delete(row)
    session.commit()
    return VersionDeleteOut(
        ok=True,
        id=version_id,
        unbound_requirement_count=len(bound_reqs),
    )


@router.post("/{version_id}/requirements/bind", response_model=VersionOut)
def bind_version_requirements(
    version_id: int,
    body: VersionBindRequirementsIn,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)
    requirements = _validate_bindable_requirements(session, row.project_id, body.requirement_ids)
    now = _utcnow()
    for req in requirements:
        req.project_id = row.project_id
        req.version_id = row.id
        req.updated_at = now
        session.add(req)
    session.commit()
    summaries = build_version_summaries(session, row.project_id, [int(row.id or 0)])
    return build_version_out(row, summary=summaries.get(int(row.id or 0)))


@router.post("/{version_id}/requirements/{requirement_id}/unbind")
def unbind_version_requirement(
    version_id: int,
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> dict:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)
    req = session.get(Requirement, requirement_id)
    if req is None or req.project_id != row.project_id or req.version_id != row.id:
        raise HTTPException(status_code=404, detail="Requirement not bound to this version")
    req.version_id = None
    req.updated_at = _utcnow()
    session.add(req)
    session.commit()
    return {"ok": True, "version_id": version_id, "requirement_id": requirement_id}


def _upsert_requirement_baseline(
    session: Session,
    *,
    project_id: int,
    jira_key: str,
    requirement_id: int,
    version_id: int,
    section_lineage_ids: list[str],
    change_class: str | None,
    now: datetime,
) -> None:
    baseline = session.exec(
        select(RequirementBaseline).where(
            RequirementBaseline.project_id == project_id,
            RequirementBaseline.jira_key == jira_key,
        )
    ).first()
    next_status = "removed" if change_class == "removed" else "active"
    if baseline is None:
        baseline = RequirementBaseline(
            project_id=project_id,
            jira_key=jira_key,
            latest_requirement_id=requirement_id,
            latest_version_id=version_id,
            section_lineage_ids_json=json.dumps(section_lineage_ids, ensure_ascii=False),
            status=next_status,
            created_at=now,
            updated_at=now,
        )
    else:
        baseline.latest_requirement_id = requirement_id
        baseline.latest_version_id = version_id
        if section_lineage_ids:
            baseline.section_lineage_ids_json = json.dumps(
                section_lineage_ids, ensure_ascii=False
            )
        baseline.status = next_status
        baseline.updated_at = now
    session.add(baseline)


@router.post("/{version_id}/requirements:batchUpsert", response_model=VersionBatchUpsertOut)
def batch_upsert_version_requirements(
    version_id: int,
    body: VersionBatchUpsertIn,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionBatchUpsertOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    version = _get_version(session, version_id, resolved_pid)
    now = _utcnow()

    results: list[BatchUpsertItemResultOut] = []
    key_map: dict[str, int] = {}
    created_count = 0
    updated_count = 0
    failed_count = 0

    for raw_item in body.items:
        raw_key = str(raw_item.get("external_key") or "").strip() if isinstance(raw_item, dict) else ""
        try:
            item = BatchUpsertRequirementItemIn.model_validate(raw_item)
        except ValidationError as exc:
            failed_count += 1
            results.append(
                BatchUpsertItemResultOut(
                    external_key=raw_key,
                    action="failed",
                    error=str(exc.errors()[0].get("msg") if exc.errors() else exc),
                )
            )
            continue

        tags = list(dict.fromkeys([t.strip() for t in item.focus_tags if t and t.strip()]))
        req_type = item.requirement_type
        if req_type == "bugfix" or "缺陷" in tags:
            req_type = "bugfix"
            if "缺陷" not in tags:
                tags.append("缺陷")

        try:
            existing = session.exec(
                select(Requirement).where(
                    Requirement.version_id == version.id,
                    Requirement.external_key == item.external_key,
                )
            ).first()

            if existing is None:
                req = Requirement(
                    project_id=version.project_id,
                    version_id=version.id,
                    external_key=item.external_key,
                    title=item.title,
                    description=item.description,
                    focus_tags_json=json.dumps(tags, ensure_ascii=False),
                    requirement_type=req_type,
                    status="active",
                    change_class=item.change_class,
                    confidence=item.confidence,
                    evidence_mode=item.evidence_mode,
                    citations_json=json.dumps(
                        [c.model_dump() for c in item.citations], ensure_ascii=False
                    ),
                    gaps_json=json.dumps(item.gaps, ensure_ascii=False),
                    manual_edited_fields_json="[]",
                    extra_json=json.dumps(item.extra, ensure_ascii=False),
                    requirement_links_json=dump_links_json(item.requirement_links),
                    defect_links_json=dump_links_json(item.defect_links),
                    created_at=now,
                    updated_at=now,
                )
                session.add(req)
                session.flush()
                req_id = int(req.id or 0)
                _upsert_requirement_baseline(
                    session,
                    project_id=version.project_id,
                    jira_key=item.external_key,
                    requirement_id=req_id,
                    version_id=int(version.id or 0),
                    section_lineage_ids=item.section_lineage_ids,
                    change_class=item.change_class,
                    now=now,
                )
                session.commit()
                created_count += 1
                key_map[item.external_key] = req_id
                results.append(
                    BatchUpsertItemResultOut(
                        external_key=item.external_key,
                        action="created",
                        requirement_id=req_id,
                    )
                )
            else:
                manual_fields = set(parse_str_list_json(existing.manual_edited_fields_json))
                skipped: list[str] = []

                def _can_update(field_name: str) -> bool:
                    if body.skip_manual_edited and field_name in manual_fields:
                        skipped.append(field_name)
                        return False
                    return True

                if _can_update("title"):
                    existing.title = item.title
                if _can_update("description"):
                    existing.description = item.description
                if _can_update("requirement_type"):
                    existing.requirement_type = req_type
                if _can_update("focus_tags"):
                    existing.focus_tags_json = json.dumps(tags, ensure_ascii=False)
                if _can_update("requirement_links"):
                    existing.requirement_links_json = dump_links_json(item.requirement_links)
                if _can_update("defect_links"):
                    existing.defect_links_json = dump_links_json(item.defect_links)

                existing.change_class = item.change_class
                existing.confidence = item.confidence
                existing.evidence_mode = item.evidence_mode
                existing.citations_json = json.dumps(
                    [c.model_dump() for c in item.citations], ensure_ascii=False
                )
                existing.gaps_json = json.dumps(item.gaps, ensure_ascii=False)
                existing.extra_json = json.dumps(item.extra, ensure_ascii=False)
                existing.updated_at = now
                session.add(existing)
                req_id = int(existing.id or 0)
                _upsert_requirement_baseline(
                    session,
                    project_id=version.project_id,
                    jira_key=item.external_key,
                    requirement_id=req_id,
                    version_id=int(version.id or 0),
                    section_lineage_ids=item.section_lineage_ids,
                    change_class=item.change_class,
                    now=now,
                )
                session.commit()
                updated_count += 1
                key_map[item.external_key] = req_id
                results.append(
                    BatchUpsertItemResultOut(
                        external_key=item.external_key,
                        action="updated",
                        requirement_id=req_id,
                        skipped_fields=skipped,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            failed_count += 1
            results.append(
                BatchUpsertItemResultOut(
                    external_key=item.external_key,
                    action="failed",
                    error=str(exc),
                )
            )

    return VersionBatchUpsertOut(
        version_id=int(version.id or 0),
        created_count=created_count,
        updated_count=updated_count,
        failed_count=failed_count,
        key_to_requirement_id=key_map,
        items=results,
    )


@router.get("/{version_id}/workflow", response_model=VersionWorkflowOut)
def get_version_workflow_route(
    version_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionWorkflowOut:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)
    return get_version_workflow(session, row.project_id, row)


@router.get("/{version_id}/export-cases")
def export_version_cases(
    version_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> Response:
    resolved_pid = _resolve_project_id(request, session, project_id, required_for_write=False)
    row = _get_version(session, version_id, resolved_pid)

    req_ids_subq = select(Requirement.id).where(
        Requirement.version_id == version_id,
        Requirement.project_id == row.project_id,
    )
    cases = list(
        session.exec(
            select(TestCase).where(
                TestCase.status == "active",
                TestCase.requirement_id.in_(req_ids_subq),
            )
        ).all()
    )
    ordered = stable_cases(cases)
    if not ordered:
        raise HTTPException(status_code=404, detail="该版本下暂无可导出的活跃测试用例")

    operator = _operator(request)
    for case in ordered:
        append_case_log(
            session,
            case,
            "export",
            before=case.content_md,
            after=case.content_md,
            reason=f"Version Markdown export: {row.name}",
            operator=operator,
            source_task_id=case.source_task_id,
            source_draft_id=case.source_draft_id,
            source_case_key=case.source_case_key,
        )
    session.commit()

    raw_filename = f"version-{row.name}-cases.md"
    safe_filename = "".join(
        ch if ch.isalnum() or ch in "._-（）()【】[]\u4e00-\u9fff" else "_"
        for ch in raw_filename
    )
    return _export_response(_markdown_export(session, ordered), safe_filename)
