"""AI Requirement Monitor REST API (/api/req-monitor)."""

from __future__ import annotations

import json
import mimetypes
from datetime import datetime, timedelta, timezone
from typing import Any, List
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlmodel import Session, col, select

from app import config
from app.db import get_session
from app.models.entities import DeliveryVersion, Project, Requirement, RequirementBaseline
from app.models.req_monitor import (
    MonitorChangeUnit,
    MonitorConfig,
    MonitorDelivery,
    MonitorDocSection,
    MonitorDocument,
    MonitorReqChangeLink,
    MonitorReqSectionLink,
    MonitorReqSnapshot,
)
from app.schemas.req_monitor import (
    CreateReqFromUnclaimedIn,
    IgnoreUnclaimedIn,
    MonitorBaseSwitchIn,
    MonitorChangeUnitOut,
    MonitorConfigOut,
    MonitorConfigTestIn,
    MonitorConfigTestOut,
    MonitorConfigUpdate,
    MonitorDeliveryOut,
    MonitorDiffOut,
    MonitorDocumentMarkdownOut,
    MonitorDocumentOut,
    MonitorRetryIn,
    MonitorSectionOut,
    MonitorSnapshotOut,
    UpdateSnapshotSectionsIn,
    VersionMonitorOverviewOut,
)
from app.services.permissions import require_admin
from app.services.projects import request_project_id, require_request_project
from app.services.req_monitor.artifactory import (
    extract_version_from_path,
    poll_artifactory_aql,
    test_artifactory_connection,
    verify_webhook_secret,
)
from app.services.req_monitor.integrations import send_monitor_notification
from app.services.req_monitor.jira_client import test_jira_connection
from app.services.req_monitor.pipeline import (
    STAGE_ORDER,
    schedule_delivery_pipeline,
    select_base_delivery,
)
from app.services.req_monitor.storage import get_blob_storage, make_version_key, sha256_bytes

router = APIRouter(prefix="/api/req-monitor", tags=["req-monitor"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json_load(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
        return val if isinstance(val, type(default)) else default
    except (json.JSONDecodeError, TypeError):
        return default


def _resolve_project_id(
    request: Request,
    session: Session,
    project_id: int | None = None,
) -> int:
    pid = project_id or request_project_id(request)
    if pid is not None:
        require_request_project(request, pid)
        proj = session.get(Project, pid)
        if proj is None or proj.status != "active":
            raise HTTPException(status_code=422, detail="Project not found or inactive")
        return int(pid)
    default_proj = session.exec(
        select(Project).where(Project.slug == "default", Project.status == "active")
    ).first()
    if default_proj is None:
        default_proj = session.exec(
            select(Project).where(Project.status == "active").order_by(col(Project.id).asc())
        ).first()
    if default_proj is None or default_proj.id is None:
        raise HTTPException(status_code=422, detail="No active project available")
    return int(default_proj.id)


def _config_out(project_id: int, row: MonitorConfig | None) -> MonitorConfigOut:
    if row is None:
        return MonitorConfigOut(
            project_id=project_id,
            jira_removed_statuses=["Won't Do", "Rejected"],
            noise_headings=["目录", "修订记录", "变更记录", "版本历史"],
        )
    return MonitorConfigOut(
        id=row.id,
        project_id=row.project_id,
        enabled=bool(row.enabled),
        artifactory_url=row.artifactory_url,
        artifactory_repo=row.artifactory_repo,
        path_pattern=row.path_pattern,
        version_regex=row.version_regex,
        has_artifactory_token=bool(row.artifactory_token),
        has_webhook_secret=bool(row.webhook_secret),
        quiet_window_minutes=row.quiet_window_minutes,
        completion_marker=row.completion_marker,
        last_poll_cursor=row.last_poll_cursor,
        last_polled_at=row.last_polled_at,
        jira_url=row.jira_url,
        jira_auth_type=row.jira_auth_type,
        jira_email=row.jira_email,
        has_jira_token=bool(row.jira_token),
        jira_acceptance_field=row.jira_acceptance_field,
        jira_removed_statuses=_json_load(row.jira_removed_statuses_json, []),
        doc_rules=_json_load(row.doc_rules_json, {}),
        revision_rules=_json_load(row.revision_rules_json, {}),
        noise_headings=_json_load(row.noise_headings_json, []),
        diff_similarity_threshold=row.diff_similarity_threshold,
        first_version_top_k=row.first_version_top_k,
        low_confidence_threshold=row.low_confidence_threshold,
        low_confidence_tag=row.low_confidence_tag,
        gitlab_enabled=bool(row.gitlab_enabled),
        gitlab_url=row.gitlab_url,
        gitlab_project_id=row.gitlab_project_id,
        has_gitlab_token=bool(row.gitlab_token),
        notify_webhook_url=row.notify_webhook_url,
        im_notify_enabled=bool(row.im_notify_enabled),
        im_channel_id=row.im_channel_id,
        im_group_name_template=row.im_group_name_template or "[{project_name}] {version} 需求分析群",
        im_notify_on_manual_upload=bool(row.im_notify_on_manual_upload),
    )


def _delivery_out(
    row: MonitorDelivery,
    *,
    base_version_map: dict[int, str] | None = None,
) -> MonitorDeliveryOut:
    base_ver = None
    if row.base_delivery_id and base_version_map:
        base_ver = base_version_map.get(int(row.base_delivery_id))
    return MonitorDeliveryOut(
        id=int(row.id or 0),
        project_id=int(row.project_id),
        config_id=row.config_id,
        version=row.version,
        trigger_source=row.trigger_source,
        archive_filename=row.archive_filename,
        sha256=row.sha256,
        status=row.status,
        failed_stage=row.failed_stage,
        error_message=row.error_message,
        stabilize_until=row.stabilize_until,
        base_delivery_id=row.base_delivery_id,
        base_version=base_ver,
        platform_version_id=row.platform_version_id,
        evidence_mode=row.evidence_mode,
        skip_jira=bool(row.skip_jira),
        use_llm=bool(row.use_llm),
        stage_metrics=_json_load(row.stage_metrics_json, {}),
        parse_logs=_json_load(row.parse_logs_json, []),
        summary_counts=_json_load(row.summary_counts_json, {}),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _get_delivery(session: Session, delivery_id: int, project_id: int) -> MonitorDelivery:
    row = session.get(MonitorDelivery, delivery_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(status_code=404, detail="Monitor delivery not found in project")
    return row


def _docs_out(session: Session, delivery_id: int) -> list[MonitorDocumentOut]:
    docs = list(
        session.exec(
            select(MonitorDocument)
            .where(MonitorDocument.delivery_id == delivery_id)
            .order_by(MonitorDocument.doc_type.asc(), MonitorDocument.id.asc())
        ).all()
    )
    sec_counts: dict[int, int] = {}
    for sec_doc_id in session.exec(
        select(MonitorDocSection.document_id).where(MonitorDocSection.delivery_id == delivery_id)
    ).all():
        sec_counts[int(sec_doc_id)] = sec_counts.get(int(sec_doc_id), 0) + 1
    return [
        MonitorDocumentOut(
            id=int(d.id or 0),
            delivery_id=int(d.delivery_id),
            doc_identity=d.doc_identity,
            filename=d.filename,
            doc_type=d.doc_type,
            diff_status=d.diff_status,
            sha256=d.sha256,
            has_markdown=bool(d.md_key),
            has_preview=bool(d.preview_key),
            section_count=sec_counts.get(int(d.id or 0), 0),
            revision_rows=_json_load(d.revision_rows_json, []),
            added_revisions=_json_load(d.added_revisions_json, []),
            audit_warnings=_json_load(d.audit_warnings_json, []),
            created_at=d.created_at,
        )
        for d in docs
    ]


def _units_out(
    session: Session,
    delivery_id: int,
    *,
    only_unclaimed: bool = False,
) -> list[MonitorChangeUnitOut]:
    stmt = select(MonitorChangeUnit).where(MonitorChangeUnit.delivery_id == delivery_id)
    if only_unclaimed:
        stmt = stmt.where(
            MonitorChangeUnit.is_unclaimed == True,  # noqa: E712
            MonitorChangeUnit.substantive == True,  # noqa: E712
        )
    units = list(session.exec(stmt.order_by(MonitorChangeUnit.id.asc())).all())
    if not units:
        return []
    unit_ids = [int(u.id) for u in units if u.id is not None]
    links = list(
        session.exec(
            select(MonitorReqChangeLink).where(col(MonitorReqChangeLink.change_unit_id).in_(unit_ids))
        ).all()
    )
    snap_ids = list({lnk.snapshot_id for lnk in links})
    snap_keys = (
        {
            int(sid): str(jkey)
            for sid, jkey in session.exec(
                select(MonitorReqSnapshot.id, MonitorReqSnapshot.jira_key).where(
                    col(MonitorReqSnapshot.id).in_(snap_ids)
                )
            ).all()
            if sid is not None
        }
        if snap_ids
        else {}
    )
    keys_by_unit: dict[int, list[str]] = {}
    for lnk in links:
        jk = snap_keys.get(lnk.snapshot_id)
        if jk:
            keys_by_unit.setdefault(lnk.change_unit_id, [])
            if jk not in keys_by_unit[lnk.change_unit_id]:
                keys_by_unit[lnk.change_unit_id].append(jk)

    return [
        MonitorChangeUnitOut(
            id=int(u.id or 0),
            delivery_id=int(u.delivery_id),
            document_id=u.document_id,
            doc_identity=u.doc_identity,
            doc_type=u.doc_type,
            section_lineage_id=u.section_lineage_id,
            heading_path=u.heading_path,
            change_type=u.change_type,
            old_text=u.old_text,
            new_text=u.new_text,
            diff_text=u.diff_text,
            pages=_json_load(u.pages_json, []),
            substantive=bool(u.substantive),
            is_unclaimed=bool(u.is_unclaimed),
            ignored=bool(u.ignored),
            claimed_jira_keys=keys_by_unit.get(int(u.id or 0), []),
        )
        for u in units
    ]


def _snapshots_out(session: Session, delivery_id: int) -> list[MonitorSnapshotOut]:
    snaps = list(
        session.exec(
            select(MonitorReqSnapshot)
            .where(MonitorReqSnapshot.delivery_id == delivery_id)
            .order_by(MonitorReqSnapshot.id.asc())
        ).all()
    )
    if not snaps:
        return []
    snap_ids = [int(s.id) for s in snaps if s.id is not None]
    c_links = list(
        session.exec(
            select(MonitorReqChangeLink).where(col(MonitorReqChangeLink.snapshot_id).in_(snap_ids))
        ).all()
    )
    s_links = list(
        session.exec(
            select(MonitorReqSectionLink).where(col(MonitorReqSectionLink.snapshot_id).in_(snap_ids))
        ).all()
    )
    cu_by_snap: dict[int, list[int]] = {}
    for lnk in c_links:
        cu_by_snap.setdefault(lnk.snapshot_id, []).append(lnk.change_unit_id)
    sec_by_snap: dict[int, list[int]] = {}
    lin_by_snap: dict[int, list[str]] = {}
    for lnk in s_links:
        sec_by_snap.setdefault(lnk.snapshot_id, []).append(lnk.section_id)
        if lnk.section_lineage_id:
            lin_by_snap.setdefault(lnk.snapshot_id, []).append(lnk.section_lineage_id)

    return [
        MonitorSnapshotOut(
            id=int(s.id or 0),
            delivery_id=int(s.delivery_id),
            jira_key=s.jira_key,
            issuetype=s.issuetype,
            requirement_type=s.requirement_type,
            title=s.title,
            summary=_json_load(s.summary_json, {}),
            confidence=float(s.confidence),
            evidence_mode=s.evidence_mode,
            change_class=s.change_class,
            platform_req_id=s.platform_req_id,
            sync_status=s.sync_status,
            error_message=s.error_message,
            matched_change_unit_ids=cu_by_snap.get(int(s.id or 0), []),
            linked_section_ids=sec_by_snap.get(int(s.id or 0), []),
            linked_section_lineages=list(dict.fromkeys(lin_by_snap.get(int(s.id or 0), []))),
            updated_at=s.updated_at,
        )
        for s in snaps
    ]


@router.get("/config", response_model=MonitorConfigOut)
def get_monitor_config(
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorConfigOut:
    pid = _resolve_project_id(request, session, project_id)
    row = session.exec(select(MonitorConfig).where(MonitorConfig.project_id == pid)).first()
    return _config_out(pid, row)


@router.put("/config", response_model=MonitorConfigOut)
def update_monitor_config(
    body: MonitorConfigUpdate,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorConfigOut:
    require_admin(request, detail="Monitoring configuration requires an administrator")
    pid = _resolve_project_id(request, session, project_id)
    row = session.exec(select(MonitorConfig).where(MonitorConfig.project_id == pid)).first()
    now = _utcnow()
    if row is None:
        row = MonitorConfig(project_id=pid, created_at=now, updated_at=now)
        session.add(row)

    fields = body.model_fields_set
    plain_fields = (
        "enabled",
        "artifactory_url",
        "artifactory_repo",
        "path_pattern",
        "version_regex",
        "quiet_window_minutes",
        "completion_marker",
        "jira_url",
        "jira_auth_type",
        "jira_email",
        "jira_acceptance_field",
        "diff_similarity_threshold",
        "first_version_top_k",
        "low_confidence_threshold",
        "low_confidence_tag",
        "gitlab_enabled",
        "gitlab_url",
        "gitlab_project_id",
        "notify_webhook_url",
        "im_notify_enabled",
        "im_group_name_template",
        "im_notify_on_manual_upload",
    )
    for f in plain_fields:
        if f in fields and getattr(body, f) is not None:
            setattr(row, f, getattr(body, f))

    if "im_channel_id" in fields:
        row.im_channel_id = body.im_channel_id

    for secret_field in ("artifactory_token", "webhook_secret", "jira_token", "gitlab_token"):
        if secret_field in fields:
            val = getattr(body, secret_field)
            if val is not None and str(val).strip():
                setattr(row, secret_field, str(val).strip())

    if "jira_removed_statuses" in fields and body.jira_removed_statuses is not None:
        row.jira_removed_statuses_json = json.dumps(body.jira_removed_statuses, ensure_ascii=False)
    if "doc_rules" in fields and body.doc_rules is not None:
        row.doc_rules_json = json.dumps(body.doc_rules, ensure_ascii=False)
    if "revision_rules" in fields and body.revision_rules is not None:
        row.revision_rules_json = json.dumps(body.revision_rules, ensure_ascii=False)
    if "noise_headings" in fields and body.noise_headings is not None:
        row.noise_headings_json = json.dumps(body.noise_headings, ensure_ascii=False)

    row.updated_at = now
    session.add(row)
    session.commit()
    session.refresh(row)
    return _config_out(pid, row)


@router.post("/config/test", response_model=MonitorConfigTestOut)
def test_monitor_config_endpoint(
    body: MonitorConfigTestIn,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorConfigTestOut:
    require_admin(request)
    pid = _resolve_project_id(request, session, project_id)
    row = session.exec(select(MonitorConfig).where(MonitorConfig.project_id == pid)).first()
    if row is None:
        return MonitorConfigTestOut(ok=False, message="尚未保存监控配置")
    if body.target == "artifactory":
        res = test_artifactory_connection(artifactory_url=row.artifactory_url, token=row.artifactory_token)
        return MonitorConfigTestOut(**res)
    if body.target == "jira":
        res = test_jira_connection(
            jira_url=row.jira_url,
            auth_type=row.jira_auth_type,
            email=row.jira_email,
            token=row.jira_token,
        )
        return MonitorConfigTestOut(**res)
    ok, msg = send_monitor_notification(
        webhook_url=row.notify_webhook_url,
        version="TEST-PING",
        status="TEST",
        summary_counts={"ping": 1},
    )
    return MonitorConfigTestOut(ok=ok, message=msg)


@router.post("/webhook/artifactory")
async def artifactory_webhook(
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8") or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    repo_key = str(data_obj.get("repo_key") or data_obj.get("repo") or "").strip()
    path = str(data_obj.get("path") or data_obj.get("name") or "").strip()

    cfg_stmt = select(MonitorConfig).where(MonitorConfig.enabled == True)  # noqa: E712
    if project_id is not None:
        cfg_stmt = cfg_stmt.where(MonitorConfig.project_id == project_id)
    elif repo_key:
        cfg_stmt = cfg_stmt.where(MonitorConfig.artifactory_repo == repo_key)
    cfg = session.exec(cfg_stmt).first()
    if cfg is None:
        raise HTTPException(status_code=404, detail="No active monitor config matched webhook")

    sig_header = request.headers.get("x-artifactory-signature") or request.headers.get("x-hub-signature-256")
    tok_header = request.headers.get("x-jfrog-event-secret") or request.headers.get("x-webhook-secret")
    if not verify_webhook_secret(
        raw_body,
        configured_secret=cfg.webhook_secret,
        signature_header=sig_header,
        token_header=tok_header,
    ):
        raise HTTPException(status_code=401, detail="Webhook signature verification failed")

    version = extract_version_from_path(path, cfg.version_regex)
    if not version:
        return {"ok": True, "ignored": True, "reason": "Path did not match version_regex"}

    now = _utcnow()
    delivery = session.exec(
        select(MonitorDelivery).where(
            MonitorDelivery.project_id == cfg.project_id,
            MonitorDelivery.version == version,
        )
    ).first()
    is_marker = bool(cfg.completion_marker and path.endswith(cfg.completion_marker))
    if delivery is None:
        delivery = MonitorDelivery(
            project_id=cfg.project_id,
            config_id=cfg.id,
            version=version,
            trigger_source="webhook",
            archive_filename=path,
            status="DETECTED" if is_marker else "STABILIZING",
            stabilize_until=None if is_marker else now + timedelta(minutes=max(0, cfg.quiet_window_minutes)),
            created_at=now,
            updated_at=now,
        )
        session.add(delivery)
    else:
        if path.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz")):
            delivery.archive_filename = path
        if delivery.status in {"DETECTED", "STABILIZING"}:
            delivery.stabilize_until = None if is_marker else now + timedelta(minutes=max(0, cfg.quiet_window_minutes))
            delivery.updated_at = now
            session.add(delivery)
    session.commit()
    session.refresh(delivery)

    if is_marker or cfg.quiet_window_minutes == 0:
        schedule_delivery_pipeline(int(delivery.id or 0), from_stage="DOWNLOADING", wait=False)

    return {"ok": True, "delivery_id": delivery.id, "version": version, "status": delivery.status}


@router.post("/poll")
def poll_artifactory_now(
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    pid = _resolve_project_id(request, session, project_id)
    cfg = session.exec(select(MonitorConfig).where(MonitorConfig.project_id == pid)).first()
    if cfg is None or not cfg.artifactory_url or not cfg.artifactory_repo:
        raise HTTPException(status_code=422, detail="请先配置 Artifactory 地址与仓库")
    try:
        items, next_cursor = poll_artifactory_aql(
            artifactory_url=cfg.artifactory_url,
            repo=cfg.artifactory_repo,
            path_pattern=cfg.path_pattern,
            token=cfg.artifactory_token,
            last_cursor=cfg.last_poll_cursor,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Artifactory 轮询失败: {exc}") from exc

    now = _utcnow()
    created_ids: list[int] = []
    for item in items:
        rel_path = f"{item.get('path', '')}/{item.get('name', '')}".strip("/")
        if not rel_path.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz")):
            continue
        ver = extract_version_from_path(rel_path, cfg.version_regex)
        if not ver:
            continue
        exists = session.exec(
            select(MonitorDelivery).where(
                MonitorDelivery.project_id == pid,
                MonitorDelivery.version == ver,
            )
        ).first()
        if exists is not None:
            continue
        delivery = MonitorDelivery(
            project_id=pid,
            config_id=cfg.id,
            version=ver,
            trigger_source="poll",
            archive_filename=rel_path,
            status="DETECTED",
            created_at=now,
            updated_at=now,
        )
        session.add(delivery)
        session.flush()
        created_ids.append(int(delivery.id or 0))
    cfg.last_poll_cursor = next_cursor
    cfg.last_polled_at = now
    session.add(cfg)
    session.commit()

    for did in created_ids:
        schedule_delivery_pipeline(did, from_stage="DOWNLOADING", wait=False)
    return {"ok": True, "discovered": len(created_ids), "delivery_ids": created_ids}


@router.post("/deliveries/upload", response_model=MonitorDeliveryOut, status_code=status.HTTP_201_CREATED)
async def upload_delivery_archive(
    request: Request,
    file: UploadFile = File(...),
    version: str = Form(..., min_length=1, max_length=120),
    base_delivery_id: int | None = Form(default=None),
    skip_jira: bool = Form(default=True),
    use_llm: bool = Form(default=False),
    wait: bool = Query(default=False),
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDeliveryOut:
    pid = _resolve_project_id(request, session, project_id)
    clean_version = version.strip()
    if not clean_version:
        raise HTTPException(status_code=422, detail="version cannot be empty")
    filename = file.filename or f"{clean_version}.zip"
    if not filename.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz")):
        raise HTTPException(status_code=422, detail="仅支持 .zip / .tar / .tar.gz 交付压缩包")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="上传文件为空")
    if len(data) > config.REQ_MONITOR_MAX_ARCHIVE_BYTES:
        raise HTTPException(status_code=413, detail="交付包超过大小限制")

    if base_delivery_id is not None:
        base_row = session.get(MonitorDelivery, base_delivery_id)
        if base_row is None or base_row.project_id != pid:
            raise HTTPException(status_code=422, detail="基线交付记录不存在或不属于当前项目")

    storage = get_blob_storage()
    archive_key = make_version_key(pid, clean_version, "raw", filename)
    storage.put_bytes(archive_key, data)
    digest = sha256_bytes(data)

    cfg = session.exec(select(MonitorConfig).where(MonitorConfig.project_id == pid)).first()
    now = _utcnow()
    existing = session.exec(
        select(MonitorDelivery).where(
            MonitorDelivery.project_id == pid,
            MonitorDelivery.version == clean_version,
        )
    ).first()
    if existing is not None:
        delivery = existing
        delivery.archive_filename = filename
        delivery.archive_key = archive_key
        delivery.sha256 = digest
        delivery.trigger_source = "manual_upload"
        delivery.base_delivery_id = base_delivery_id
        delivery.skip_jira = bool(skip_jira)
        delivery.use_llm = bool(use_llm)
        delivery.status = "DETECTED"
        delivery.failed_stage = None
        delivery.error_message = None
        delivery.updated_at = now
    else:
        resolved_base_id = base_delivery_id
        if resolved_base_id is None:
            auto_base = select_base_delivery(session, project_id=pid, version=clean_version)
            resolved_base_id = auto_base.id if auto_base else None
        delivery = MonitorDelivery(
            project_id=pid,
            config_id=cfg.id if cfg else None,
            version=clean_version,
            trigger_source="manual_upload",
            archive_filename=filename,
            archive_key=archive_key,
            sha256=digest,
            status="DETECTED",
            base_delivery_id=resolved_base_id,
            skip_jira=bool(skip_jira),
            use_llm=bool(use_llm),
            created_at=now,
            updated_at=now,
        )
    session.add(delivery)
    session.commit()
    session.refresh(delivery)

    schedule_delivery_pipeline(int(delivery.id or 0), from_stage="DOWNLOADING", wait=wait)
    session.expire_all()
    refreshed = session.get(MonitorDelivery, delivery.id) or delivery
    base_map = {}
    if refreshed.base_delivery_id:
        base_d = session.get(MonitorDelivery, refreshed.base_delivery_id)
        if base_d:
            base_map[int(base_d.id or 0)] = base_d.version
    return _delivery_out(refreshed, base_version_map=base_map)


@router.get("/deliveries", response_model=List[MonitorDeliveryOut])
def list_deliveries(
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    status_filter: str | None = Query(default=None, alias="status"),
    session: Session = Depends(get_session),
) -> list[MonitorDeliveryOut]:
    pid = _resolve_project_id(request, session, project_id)
    stmt = select(MonitorDelivery).where(MonitorDelivery.project_id == pid)
    if status_filter:
        stmt = stmt.where(MonitorDelivery.status == status_filter)
    rows = list(session.exec(stmt.order_by(col(MonitorDelivery.id).desc())).all())
    base_map = {int(r.id): r.version for r in rows if r.id is not None}
    missing_base = {int(r.base_delivery_id) for r in rows if r.base_delivery_id and int(r.base_delivery_id) not in base_map}
    if missing_base:
        for b_id, b_ver in session.exec(
            select(MonitorDelivery.id, MonitorDelivery.version).where(col(MonitorDelivery.id).in_(missing_base))
        ).all():
            if b_id is not None:
                base_map[int(b_id)] = str(b_ver)
    return [_delivery_out(r, base_version_map=base_map) for r in rows]


@router.get("/deliveries/{delivery_id}", response_model=MonitorDeliveryOut)
def get_delivery(
    delivery_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDeliveryOut:
    pid = _resolve_project_id(request, session, project_id)
    row = _get_delivery(session, delivery_id, pid)
    base_map = {}
    if row.base_delivery_id:
        b = session.get(MonitorDelivery, row.base_delivery_id)
        if b:
            base_map[int(b.id or 0)] = b.version
    return _delivery_out(row, base_version_map=base_map)


@router.post("/deliveries/{delivery_id}/start", response_model=MonitorDeliveryOut)
def start_stabilizing_delivery(
    delivery_id: int,
    request: Request,
    wait: bool = Query(default=False),
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDeliveryOut:
    pid = _resolve_project_id(request, session, project_id)
    row = _get_delivery(session, delivery_id, pid)
    row.stabilize_until = None
    row.status = "DETECTED"
    session.add(row)
    session.commit()
    schedule_delivery_pipeline(delivery_id, from_stage="DOWNLOADING", wait=wait)
    session.expire_all()
    return _delivery_out(session.get(MonitorDelivery, delivery_id) or row)


@router.post("/deliveries/{delivery_id}/retry", response_model=MonitorDeliveryOut)
def retry_delivery(
    delivery_id: int,
    body: MonitorRetryIn,
    request: Request,
    wait: bool = Query(default=False),
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDeliveryOut:
    pid = _resolve_project_id(request, session, project_id)
    row = _get_delivery(session, delivery_id, pid)
    stage = (body.from_stage or row.failed_stage or "DOWNLOADING").upper()
    if stage not in STAGE_ORDER:
        raise HTTPException(status_code=422, detail=f"Invalid stage: {stage}")
    if body.use_llm is not None:
        row.use_llm = bool(body.use_llm)
        row.updated_at = _utcnow()
        session.add(row)
        session.commit()
    schedule_delivery_pipeline(delivery_id, from_stage=stage, wait=wait)
    session.expire_all()
    return _delivery_out(session.get(MonitorDelivery, delivery_id) or row)


@router.patch("/deliveries/{delivery_id}/base", response_model=MonitorDeliveryOut)
def switch_delivery_base(
    delivery_id: int,
    body: MonitorBaseSwitchIn,
    request: Request,
    wait: bool = Query(default=False),
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDeliveryOut:
    pid = _resolve_project_id(request, session, project_id)
    row = _get_delivery(session, delivery_id, pid)
    if body.base_delivery_id == delivery_id:
        raise HTTPException(status_code=422, detail="不能选择自身作为基线版本")
    if body.base_delivery_id is not None:
        base_row = session.get(MonitorDelivery, body.base_delivery_id)
        if base_row is None or base_row.project_id != pid:
            raise HTTPException(status_code=422, detail="基线版本不存在或不属于当前项目")
    row.base_delivery_id = body.base_delivery_id
    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    if body.rerun:
        schedule_delivery_pipeline(delivery_id, from_stage="DIFFING", wait=wait)
    session.expire_all()
    refreshed = session.get(MonitorDelivery, delivery_id) or row
    base_map = {}
    if refreshed.base_delivery_id:
        b = session.get(MonitorDelivery, refreshed.base_delivery_id)
        if b:
            base_map[int(b.id or 0)] = b.version
    return _delivery_out(refreshed, base_version_map=base_map)


@router.get("/deliveries/{delivery_id}/documents", response_model=List[MonitorDocumentOut])
def list_delivery_documents(
    delivery_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> list[MonitorDocumentOut]:
    pid = _resolve_project_id(request, session, project_id)
    _get_delivery(session, delivery_id, pid)
    return _docs_out(session, delivery_id)


@router.get("/deliveries/{delivery_id}/documents/{doc_id}/markdown", response_model=MonitorDocumentMarkdownOut)
def get_document_markdown(
    delivery_id: int,
    doc_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDocumentMarkdownOut:
    pid = _resolve_project_id(request, session, project_id)
    _get_delivery(session, delivery_id, pid)
    doc = session.get(MonitorDocument, doc_id)
    if doc is None or doc.delivery_id != delivery_id:
        raise HTTPException(status_code=404, detail="Document not found")
    storage = get_blob_storage()
    md_text = ""
    if doc.md_key and storage.exists(doc.md_key):
        md_text = storage.get_bytes(doc.md_key).decode("utf-8", errors="replace")
    sections = list(
        session.exec(
            select(MonitorDocSection)
            .where(MonitorDocSection.document_id == doc_id)
            .order_by(MonitorDocSection.sort_order.asc(), MonitorDocSection.id.asc())
        ).all()
    )
    doc_out = next((d for d in _docs_out(session, delivery_id) if d.id == doc_id), None)
    assert doc_out is not None
    return MonitorDocumentMarkdownOut(
        document=doc_out,
        markdown=md_text,
        sections=[
            MonitorSectionOut(
                id=int(s.id or 0),
                document_id=int(s.document_id),
                section_lineage_id=s.section_lineage_id,
                heading_path=s.heading_path,
                numbering=s.numbering,
                title_norm=s.title_norm,
                level=s.level,
                sort_order=s.sort_order,
                content_md=s.content_md,
                content_hash=s.content_hash,
                page_start=s.page_start,
                page_end=s.page_end,
            )
            for s in sections
        ],
    )


@router.get("/deliveries/{delivery_id}/documents/{doc_id}/preview")
def download_or_preview_document(
    delivery_id: int,
    doc_id: int,
    request: Request,
    download: bool = Query(default=False),
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> Response:
    pid = _resolve_project_id(request, session, project_id)
    _get_delivery(session, delivery_id, pid)
    doc = session.get(MonitorDocument, doc_id)
    if doc is None or doc.delivery_id != delivery_id:
        raise HTTPException(status_code=404, detail="Document not found")
    storage = get_blob_storage()
    if not download and doc.preview_key and storage.exists(doc.preview_key):
        data = storage.get_bytes(doc.preview_key)
        media_type = "application/pdf"
        out_name = f"{doc.filename}.pdf" if not doc.filename.lower().endswith(".pdf") else doc.filename
    elif doc.raw_key and storage.exists(doc.raw_key):
        data = storage.get_bytes(doc.raw_key)
        media_type = mimetypes.guess_type(doc.filename)[0] or "application/octet-stream"
        out_name = doc.filename
    else:
        raise HTTPException(status_code=404, detail="Document file unavailable")

    disp = "attachment" if download else "inline"
    encoded = quote(out_name)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f"{disp}; filename*=UTF-8''{encoded}"},
    )


@router.get("/deliveries/{delivery_id}/diff", response_model=MonitorDiffOut)
def get_delivery_diff(
    delivery_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDiffOut:
    pid = _resolve_project_id(request, session, project_id)
    delivery = _get_delivery(session, delivery_id, pid)
    base_ver = None
    if delivery.base_delivery_id:
        b = session.get(MonitorDelivery, delivery.base_delivery_id)
        base_ver = b.version if b else None
    return MonitorDiffOut(
        delivery_id=delivery_id,
        version=delivery.version,
        base_delivery_id=delivery.base_delivery_id,
        base_version=base_ver,
        evidence_mode=delivery.evidence_mode,
        documents=_docs_out(session, delivery_id),
        change_units=_units_out(session, delivery_id),
    )


@router.get("/deliveries/{delivery_id}/snapshots", response_model=List[MonitorSnapshotOut])
def list_delivery_snapshots(
    delivery_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> list[MonitorSnapshotOut]:
    pid = _resolve_project_id(request, session, project_id)
    _get_delivery(session, delivery_id, pid)
    return _snapshots_out(session, delivery_id)


@router.post("/deliveries/{delivery_id}/snapshots/{snapshot_id}/resynthesize", response_model=MonitorDeliveryOut)
def resynthesize_snapshot(
    delivery_id: int,
    snapshot_id: int,
    request: Request,
    wait: bool = Query(default=True),
    use_llm: bool | None = Query(default=None),
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorDeliveryOut:
    pid = _resolve_project_id(request, session, project_id)
    row = _get_delivery(session, delivery_id, pid)
    snap = session.get(MonitorReqSnapshot, snapshot_id)
    if snap is None or snap.delivery_id != delivery_id:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    if use_llm is not None:
        row.use_llm = bool(use_llm)
        row.updated_at = _utcnow()
        session.add(row)
        session.commit()
    schedule_delivery_pipeline(delivery_id, from_stage="MAPPING", wait=wait)
    session.expire_all()
    return _delivery_out(session.get(MonitorDelivery, delivery_id) or row)


@router.put("/deliveries/{delivery_id}/snapshots/{snapshot_id}/sections", response_model=MonitorSnapshotOut)
def update_snapshot_sections(
    delivery_id: int,
    snapshot_id: int,
    body: UpdateSnapshotSectionsIn,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> MonitorSnapshotOut:
    """Persist manual requirement <-> section correction and write back to RequirementBaseline."""
    pid = _resolve_project_id(request, session, project_id)
    delivery = _get_delivery(session, delivery_id, pid)
    snap = session.get(MonitorReqSnapshot, snapshot_id)
    if snap is None or snap.delivery_id != delivery_id:
        raise HTTPException(status_code=404, detail="Snapshot not found")

    sec_ids = list(dict.fromkeys(int(sid) for sid in body.section_ids if sid > 0))
    sections = (
        list(
            session.exec(
                select(MonitorDocSection).where(
                    MonitorDocSection.delivery_id == delivery_id,
                    col(MonitorDocSection.id).in_(sec_ids),
                )
            ).all()
        )
        if sec_ids
        else []
    )
    if len(sections) != len(sec_ids):
        raise HTTPException(status_code=422, detail="部分章节不存在于当前交付版本中")

    for old in session.exec(
        select(MonitorReqSectionLink).where(MonitorReqSectionLink.snapshot_id == snapshot_id)
    ).all():
        session.delete(old)

    lineages: list[str] = []
    for sec in sections:
        if sec.section_lineage_id:
            lineages.append(sec.section_lineage_id)
        session.add(
            MonitorReqSectionLink(
                snapshot_id=snapshot_id,
                section_id=int(sec.id or 0),
                section_lineage_id=sec.section_lineage_id,
                role="MANUAL",
                is_manual=True,
            )
        )

    baseline = session.exec(
        select(RequirementBaseline).where(
            RequirementBaseline.project_id == delivery.project_id,
            RequirementBaseline.jira_key == snap.jira_key,
        )
    ).first()
    now = _utcnow()
    if baseline is not None:
        baseline.section_lineage_ids_json = json.dumps(list(dict.fromkeys(lineages)), ensure_ascii=False)
        baseline.updated_at = now
        session.add(baseline)

    snap.updated_at = now
    session.add(snap)
    session.commit()
    return next(s for s in _snapshots_out(session, delivery_id) if s.id == snapshot_id)


@router.get("/deliveries/{delivery_id}/unclaimed", response_model=List[MonitorChangeUnitOut])
def list_unclaimed_changes(
    delivery_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> list[MonitorChangeUnitOut]:
    pid = _resolve_project_id(request, session, project_id)
    _get_delivery(session, delivery_id, pid)
    return _units_out(session, delivery_id, only_unclaimed=True)


@router.post("/deliveries/{delivery_id}/unclaimed/{change_unit_id}/create-requirement")
def create_requirement_from_unclaimed(
    delivery_id: int,
    change_unit_id: int,
    body: CreateReqFromUnclaimedIn,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    pid = _resolve_project_id(request, session, project_id)
    delivery = _get_delivery(session, delivery_id, pid)
    unit = session.get(MonitorChangeUnit, change_unit_id)
    if unit is None or unit.delivery_id != delivery_id:
        raise HTTPException(status_code=404, detail="Change unit not found")

    now = _utcnow()
    tags = ["缺陷"] if body.requirement_type == "bugfix" else []
    ext_key = (body.external_key or "").strip() or None
    req = Requirement(
        project_id=pid,
        version_id=delivery.platform_version_id,
        external_key=ext_key,
        title=body.title.strip(),
        description=f"由未关联文档变更补充创建（{unit.doc_identity} > {unit.heading_path}）：\n\n{unit.new_text or unit.diff_text}",
        focus_tags_json=json.dumps(tags, ensure_ascii=False),
        requirement_type=body.requirement_type,
        status="active",
        change_class="added",
        confidence=1.0,
        evidence_mode="diff",
        citations_json=json.dumps(
            [
                {
                    "doc": unit.doc_identity,
                    "heading_path": unit.heading_path,
                    "pages": _json_load(unit.pages_json, []),
                    "doc_id": unit.document_id,
                    "section_lineage_id": unit.section_lineage_id,
                }
            ],
            ensure_ascii=False,
        ),
        created_at=now,
        updated_at=now,
    )
    session.add(req)
    unit.is_unclaimed = False
    session.add(unit)
    session.commit()
    session.refresh(req)
    return {"ok": True, "requirement_id": req.id, "change_unit_id": change_unit_id}


@router.post("/deliveries/{delivery_id}/unclaimed/{change_unit_id}/ignore")
def ignore_unclaimed_change(
    delivery_id: int,
    change_unit_id: int,
    body: IgnoreUnclaimedIn,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    pid = _resolve_project_id(request, session, project_id)
    _get_delivery(session, delivery_id, pid)
    unit = session.get(MonitorChangeUnit, change_unit_id)
    if unit is None or unit.delivery_id != delivery_id:
        raise HTTPException(status_code=404, detail="Change unit not found")
    unit.ignored = bool(body.ignored)
    session.add(unit)
    session.commit()
    return {"ok": True, "change_unit_id": change_unit_id, "ignored": unit.ignored}


@router.get("/versions/{version_id}/overview", response_model=VersionMonitorOverviewOut)
def get_version_monitor_overview(
    version_id: int,
    request: Request,
    project_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
) -> VersionMonitorOverviewOut:
    pid = _resolve_project_id(request, session, project_id)
    ver = session.get(DeliveryVersion, version_id)
    if ver is None or ver.project_id != pid:
        raise HTTPException(status_code=404, detail="Version not found in project")

    delivery: MonitorDelivery | None = None
    if ver.monitor_delivery_id:
        delivery = session.get(MonitorDelivery, ver.monitor_delivery_id)
    if delivery is None:
        delivery = session.exec(
            select(MonitorDelivery)
            .where(
                MonitorDelivery.project_id == pid,
                MonitorDelivery.platform_version_id == version_id,
            )
            .order_by(col(MonitorDelivery.id).desc())
        ).first()
    if delivery is None:
        return VersionMonitorOverviewOut(platform_version_id=version_id)

    base_map = {}
    if delivery.base_delivery_id:
        b = session.get(MonitorDelivery, delivery.base_delivery_id)
        if b:
            base_map[int(b.id or 0)] = b.version
    did = int(delivery.id or 0)
    return VersionMonitorOverviewOut(
        platform_version_id=version_id,
        delivery=_delivery_out(delivery, base_version_map=base_map),
        documents=_docs_out(session, did),
        snapshots=_snapshots_out(session, did),
        unclaimed_changes=_units_out(session, did, only_unclaimed=True),
    )
