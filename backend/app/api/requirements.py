from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import or_
from sqlmodel import Session, select

from app import config
from app.config import ensure_data_dirs
from app.db import get_session
from app.models.entities import (
    DeliveryVersion,
    GenerationTask,
    Project,
    Requirement,
    RequirementBaseline,
    TestCase,
)
from app.schemas.requirements import (
    RequirementCreate,
    RequirementDocImportOut,
    RequirementOut,
    RequirementSourceBlocks,
    RequirementTimelineItemOut,
    RequirementTimelineOut,
    RequirementUpdate,
    RequirementWorkflowOut,
)
from app.services.delivery_trace import (
    build_requirement_out,
    build_requirement_summaries,
    dump_links_json,
    dump_source_blocks_json,
    get_requirement_workflow,
    parse_dict_json,
    parse_source_blocks_json,
    parse_str_list_json,
)
from app.services.parse_document import parse_document
from app.services.paths import (
    make_raw_filename,
    raw_path_for,
    relative_raw_stored_path,
)

router = APIRouter(prefix="/api/requirements", tags=["requirements"])

_VALID_REQUIREMENT_TYPES = frozenset({"feature", "bugfix"})
_VALID_REQUIREMENT_STATUSES = frozenset({"active", "archived"})
_VALID_CHANGE_CLASSES = frozenset(
    {"first_import", "added", "modified", "continued", "continued_doc_changed", "removed"}
)
_MANUAL_TRACKED_FIELDS = (
    "title",
    "description",
    "focus_tags",
    "requirement_type",
    "requirement_links",
    "defect_links",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _tags_list(row: Requirement) -> list[str]:
    try:
        tags = json.loads(row.focus_tags_json or "[]")
    except json.JSONDecodeError:
        tags = []
    if not isinstance(tags, list):
        return []
    return [str(t) for t in tags]


def to_requirement_out(
    row: Requirement,
    *,
    version_name: str | None = None,
    workflow_summary=None,
) -> RequirementOut:
    return build_requirement_out(
        row,
        version_name=version_name,
        workflow_summary=workflow_summary,
    )


def _get_requirement_scoped(
    session: Session,
    requirement_id: int,
    request: Request,
    project_id: int | None = None,
) -> Requirement:
    from app.services.projects import request_project_id, require_request_project

    row = session.get(Requirement, requirement_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Requirement not found")
    target_pid = project_id or request_project_id(request)
    if target_pid is not None:
        require_request_project(request, target_pid)
        if row.project_id != target_pid:
            raise HTTPException(status_code=404, detail="Requirement not found in project")
    elif row.project_id is not None:
        require_request_project(request, row.project_id)
    return row


def _enrich_single_requirement(session: Session, row: Requirement) -> RequirementOut:
    version = (
        session.get(DeliveryVersion, row.version_id)
        if row.version_id is not None
        else None
    )
    summaries = build_requirement_summaries(session, row.project_id, [int(row.id or 0)])
    return to_requirement_out(
        row,
        version_name=version.name if version is not None else None,
        workflow_summary=summaries.get(int(row.id or 0)),
    )


@router.post("", response_model=RequirementOut)
def create_requirement(
    body: RequirementCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> RequirementOut:
    from app.services.projects import request_project_id, require_request_project

    current_project_id = request_project_id(request)
    target_project_id = body.project_id or current_project_id
    if target_project_id is not None:
        require_request_project(request, target_project_id)
        project = session.get(Project, target_project_id)
        if project is None or project.status != "active":
            raise HTTPException(status_code=422, detail="Project not found or inactive")

    version: DeliveryVersion | None = None
    if body.version_id is not None:
        version = session.get(DeliveryVersion, body.version_id)
        if version is None:
            raise HTTPException(status_code=422, detail="Version not found")
        if target_project_id is not None and version.project_id != target_project_id:
            raise HTTPException(status_code=422, detail="Version belongs to another project")
        if target_project_id is None:
            target_project_id = version.project_id

    initial_blocks = body.source_blocks or RequirementSourceBlocks()
    if body.user_supplement is not None:
        cleaned_supp = body.user_supplement.strip()
        initial_blocks.user_supplement = cleaned_supp
        if cleaned_supp:
            initial_blocks.user_supplement_updated_at = _utcnow().isoformat(timespec="seconds")

    row = Requirement(
        project_id=target_project_id,
        version_id=body.version_id,
        external_key=(body.external_key.strip() or None) if body.external_key else None,
        title=body.title,
        description=body.description,
        focus_tags_json=json.dumps(body.focus_tags or [], ensure_ascii=False),
        source_filename=body.source_filename or None,
        requirement_type=body.requirement_type,
        status="active",
        change_class=body.change_class,
        confidence=body.confidence,
        evidence_mode=body.evidence_mode,
        citations_json=json.dumps(
            [c.model_dump() for c in (body.citations or [])], ensure_ascii=False
        ),
        gaps_json=json.dumps(body.gaps or [], ensure_ascii=False),
        manual_edited_fields_json="[]",
        extra_json=json.dumps(body.extra or {}, ensure_ascii=False),
        source_blocks_json=dump_source_blocks_json(initial_blocks),
        requirement_links_json=dump_links_json(body.requirement_links),
        defect_links_json=dump_links_json(body.defect_links),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _enrich_single_requirement(session, row)


@router.post("/import-doc", response_model=RequirementDocImportOut)
async def import_requirement_doc(
    file: UploadFile = File(...),
    project_id: int | None = Query(default=None, ge=1),
) -> RequirementDocImportOut:
    """Parse an uploaded requirement document for the workbench form.

    The raw file is archived under ``data/raw/sources/`` exactly like document
    uploads, but no Document row is created and Wiki ingestion is never
    triggered: a requirement document is user input, not knowledge.
    """
    ensure_data_dirs()
    filename = file.filename or "upload.bin"
    suffix = Path(filename).suffix.lower()
    if suffix not in config.ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file extension: {suffix or '(none)'}",
        )

    content = await file.read()
    if len(content) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"File exceeds max size of {config.MAX_UPLOAD_BYTES} bytes",
        )

    stored_name = make_raw_filename(filename)
    abs_path = raw_path_for(stored_name)
    abs_path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    try:
        parsed = parse_document(abs_path)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Parse failed: {exc}") from exc
    text = (parsed.text or "").strip()
    if len(text) < 20:
        raise HTTPException(
            status_code=422,
            detail="Parse failed: parsed document has no extractable text",
        )

    title = (Path(filename).stem or "").strip()[:120]
    return RequirementDocImportOut(
        title=title,
        text=text,
        char_count=len(text),
        stored_path=relative_raw_stored_path(stored_name),
        sha256=digest,
    )


@router.get("", response_model=List[RequirementOut])
def list_requirements(
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    version_id: int | None = Query(default=None, ge=1),
    unassigned_version: bool = Query(default=False),
    external_key: str | None = Query(default=None, max_length=160),
    requirement_type: str | None = Query(default=None),
    change_class: str | None = Query(default=None),
    tag: str | None = Query(default=None, max_length=60),
    status: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    keyword: str | None = Query(default=None, max_length=200),
    session: Session = Depends(get_session),
) -> list[RequirementOut]:
    from app.services.projects import request_project_id

    effective_project_id = project_id or request_project_id(request)
    if requirement_type not in {None, ""} and requirement_type not in _VALID_REQUIREMENT_TYPES:
        raise HTTPException(status_code=422, detail="requirement_type must be feature or bugfix")
    if status not in {None, ""} and status not in _VALID_REQUIREMENT_STATUSES:
        raise HTTPException(status_code=422, detail="status must be active or archived")
    if change_class not in {None, ""} and change_class not in _VALID_CHANGE_CLASSES:
        raise HTTPException(status_code=422, detail="Unsupported change_class")

    statement = select(Requirement)
    if effective_project_id is not None:
        statement = statement.where(Requirement.project_id == effective_project_id)
    if version_id is not None:
        statement = statement.where(Requirement.version_id == version_id)
    elif unassigned_version:
        statement = statement.where(Requirement.version_id.is_(None))
    if external_key and external_key.strip():
        statement = statement.where(Requirement.external_key == external_key.strip())
    if requirement_type:
        statement = statement.where(Requirement.requirement_type == requirement_type)
    if change_class:
        statement = statement.where(Requirement.change_class == change_class)
    if tag and tag.strip():
        statement = statement.where(Requirement.focus_tags_json.ilike(f'%"{tag.strip()}"%'))
    if status:
        statement = statement.where(Requirement.status == status)
    elif not include_archived:
        statement = statement.where(Requirement.status != "archived")
    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        statement = statement.where(
            or_(
                Requirement.title.ilike(pattern),
                Requirement.description.ilike(pattern),
                Requirement.focus_tags_json.ilike(pattern),
                Requirement.external_key.ilike(pattern),
                Requirement.source_blocks_json.ilike(pattern),
            )
        )

    rows = list(session.exec(statement.order_by(Requirement.id.desc())).all())
    if not rows:
        return []

    req_ids = [int(r.id) for r in rows if r.id is not None]
    version_ids = list({int(r.version_id) for r in rows if r.version_id is not None})
    version_name_map: dict[int, str] = (
        {
            int(vid): str(name)
            for vid, name in session.exec(
                select(DeliveryVersion.id, DeliveryVersion.name).where(
                    DeliveryVersion.id.in_(version_ids)
                )
            ).all()
            if vid is not None
        }
        if version_ids
        else {}
    )
    summaries = build_requirement_summaries(session, effective_project_id, req_ids)
    return [
        to_requirement_out(
            r,
            version_name=version_name_map.get(int(r.version_id))
            if r.version_id is not None
            else None,
            workflow_summary=summaries.get(int(r.id or 0)),
        )
        for r in rows
    ]


@router.get("/{requirement_id}", response_model=RequirementOut)
def get_requirement(
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> RequirementOut:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    return _enrich_single_requirement(session, row)


@router.patch("/{requirement_id}", response_model=RequirementOut)
def update_requirement(
    requirement_id: int,
    body: RequirementUpdate,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> RequirementOut:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    fields = body.model_fields_set
    now = _utcnow()

    manual_fields = set(parse_str_list_json(row.manual_edited_fields_json))
    if body.clear_manual_lock:
        manual_fields.clear()

    if "title" in fields and body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="title cannot be empty")
        if title != row.title:
            manual_fields.add("title")
        row.title = title
    if "description" in fields and body.description is not None:
        if body.description != row.description:
            manual_fields.add("description")
        row.description = body.description
    if "focus_tags" in fields and body.focus_tags is not None:
        next_tags = json.dumps(body.focus_tags, ensure_ascii=False)
        if next_tags != row.focus_tags_json:
            manual_fields.add("focus_tags")
        row.focus_tags_json = next_tags
    if "requirement_type" in fields and body.requirement_type is not None:
        if body.requirement_type != row.requirement_type:
            manual_fields.add("requirement_type")
        row.requirement_type = body.requirement_type
    if "requirement_links" in fields and body.requirement_links is not None:
        next_req_links = dump_links_json(body.requirement_links)
        if next_req_links != row.requirement_links_json:
            manual_fields.add("requirement_links")
        row.requirement_links_json = next_req_links
    if "defect_links" in fields and body.defect_links is not None:
        next_def_links = dump_links_json(body.defect_links)
        if next_def_links != row.defect_links_json:
            manual_fields.add("defect_links")
        row.defect_links_json = next_def_links
    if "external_key" in fields:
        row.external_key = (body.external_key.strip() or None) if body.external_key else None
    if "change_class" in fields:
        row.change_class = body.change_class
    if "confidence" in fields:
        row.confidence = body.confidence
    if "evidence_mode" in fields:
        row.evidence_mode = body.evidence_mode
    if "citations" in fields and body.citations is not None:
        row.citations_json = json.dumps(
            [c.model_dump() for c in body.citations], ensure_ascii=False
        )
    if "gaps" in fields and body.gaps is not None:
        row.gaps_json = json.dumps(body.gaps, ensure_ascii=False)
    if "extra" in fields and body.extra is not None:
        row.extra_json = json.dumps(body.extra, ensure_ascii=False)
    if "source_blocks" in fields and body.source_blocks is not None:
        row.source_blocks_json = dump_source_blocks_json(body.source_blocks)
    if "user_supplement" in fields and body.user_supplement is not None:
        blocks = parse_source_blocks_json(getattr(row, "source_blocks_json", "{}"))
        next_supp = body.user_supplement.strip()
        if next_supp != blocks.user_supplement:
            blocks.user_supplement = next_supp
            blocks.user_supplement_updated_at = now.isoformat(timespec="seconds")
            extra_dict = parse_dict_json(getattr(row, "extra_json", "{}"))
            if extra_dict.get("delivery_id") and extra_dict.get("snapshot_id"):
                blocks.summary_stale = True
        row.source_blocks_json = dump_source_blocks_json(blocks)
    if "version_id" in fields:
        if body.version_id is None:
            row.version_id = None
        else:
            version = session.get(DeliveryVersion, body.version_id)
            if version is None:
                raise HTTPException(status_code=422, detail="Version not found")
            if row.project_id is not None and version.project_id != row.project_id:
                raise HTTPException(status_code=422, detail="Version belongs to another project")
            row.version_id = body.version_id
    if "status" in fields and body.status is not None:
        if body.status == "archived" and row.status != "archived":
            row.status = "archived"
            row.archived_at = now
        elif body.status == "active" and row.status != "active":
            row.status = "active"
            row.archived_at = None

    row.manual_edited_fields_json = json.dumps(
        [f for f in _MANUAL_TRACKED_FIELDS if f in manual_fields],
        ensure_ascii=False,
    )
    row.updated_at = now
    session.add(row)
    session.commit()
    session.refresh(row)
    return _enrich_single_requirement(session, row)


@router.post("/{requirement_id}/archive", response_model=RequirementOut)
def archive_requirement(
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> RequirementOut:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    if row.status != "archived":
        now = _utcnow()
        row.status = "archived"
        row.archived_at = now
        row.updated_at = now
        session.add(row)
        session.commit()
        session.refresh(row)
    return _enrich_single_requirement(session, row)


@router.post("/{requirement_id}/restore", response_model=RequirementOut)
def restore_requirement(
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> RequirementOut:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    if row.status != "active":
        row.status = "active"
        row.archived_at = None
        row.updated_at = _utcnow()
        session.add(row)
        session.commit()
        session.refresh(row)
    return _enrich_single_requirement(session, row)


@router.delete("/{requirement_id}")
def delete_requirement(
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> dict:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    has_task = session.exec(
        select(GenerationTask.id).where(GenerationTask.requirement_id == requirement_id)
    ).first()
    has_case = session.exec(
        select(TestCase.id).where(TestCase.requirement_id == requirement_id)
    ).first()
    if has_task is not None or has_case is not None:
        raise HTTPException(
            status_code=409,
            detail="该需求已关联生成任务或测试用例，无法彻底删除，请改用归档功能",
        )
    session.delete(row)
    session.commit()
    return {"ok": True, "id": requirement_id}


@router.get("/{requirement_id}/workflow", response_model=RequirementWorkflowOut)
def get_requirement_workflow_route(
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> RequirementWorkflowOut:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    return get_requirement_workflow(session, row.project_id, row)


@router.get("/{requirement_id}/timeline", response_model=RequirementTimelineOut)
def get_requirement_timeline(
    requirement_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> RequirementTimelineOut:
    row = _get_requirement_scoped(session, requirement_id, request, project_id)
    ext_key = (row.external_key or "").strip() or None
    if ext_key and row.project_id is not None:
        peers = list(
            session.exec(
                select(Requirement)
                .where(
                    Requirement.project_id == row.project_id,
                    Requirement.external_key == ext_key,
                )
                .order_by(Requirement.created_at.desc(), Requirement.id.desc())
            ).all()
        )
        baseline = session.exec(
            select(RequirementBaseline).where(
                RequirementBaseline.project_id == row.project_id,
                RequirementBaseline.jira_key == ext_key,
            )
        ).first()
    else:
        peers = [row]
        baseline = None

    peer_ids = [int(p.id) for p in peers if p.id is not None]
    version_ids = list({int(p.version_id) for p in peers if p.version_id is not None})
    version_name_map: dict[int, str] = (
        {
            int(vid): str(name)
            for vid, name in session.exec(
                select(DeliveryVersion.id, DeliveryVersion.name).where(
                    DeliveryVersion.id.in_(version_ids)
                )
            ).all()
            if vid is not None
        }
        if version_ids
        else {}
    )
    summaries = build_requirement_summaries(session, row.project_id, peer_ids)
    items = [
        RequirementTimelineItemOut(
            requirement_id=int(p.id or 0),
            version_id=p.version_id,
            version_name=version_name_map.get(int(p.version_id))
            if p.version_id is not None
            else None,
            title=p.title,
            requirement_type=p.requirement_type or "feature",
            status=p.status or "active",
            change_class=p.change_class,
            confidence=p.confidence,
            evidence_mode=p.evidence_mode,
            task_count=(summaries.get(int(p.id or 0)).task_count if summaries.get(int(p.id or 0)) else 0),
            active_case_count=(
                summaries.get(int(p.id or 0)).active_case_count
                if summaries.get(int(p.id or 0))
                else 0
            ),
            created_at=p.created_at,
            updated_at=p.updated_at,
        )
        for p in peers
    ]
    return RequirementTimelineOut(
        requirement_id=int(row.id or 0),
        external_key=ext_key,
        baseline_status=baseline.status if baseline is not None else None,
        items=items,
    )
