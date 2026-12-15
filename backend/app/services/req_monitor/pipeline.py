"""Requirement Monitor pipeline state machine, sync to CaseGen & background runner."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, col, select

from app import config
from app.db import get_engine
from app.models.entities import DeliveryVersion, Requirement, RequirementBaseline
from app.models.req_monitor import (
    MonitorChangeUnit,
    MonitorConfig,
    MonitorDelivery,
    MonitorDocSection,
    MonitorDocument,
    MonitorManifestItem,
    MonitorReqChangeLink,
    MonitorReqSectionLink,
    MonitorReqSnapshot,
)
from app.services.im.notifier import notify_delivery_completed, notify_delivery_received
from app.services.req_monitor.artifactory import download_artifactory_artifact, semantic_version_key
from app.services.req_monitor.doc_converter import convert_document_bytes
from app.services.req_monitor.integrations import export_gitlab_snapshot, send_monitor_notification
from app.services.req_monitor.jira_client import fetch_jira_issues
from app.services.req_monitor.manifest import parse_manifest
from app.services.req_monitor.matcher_and_synthesizer import run_matching_synthesis_and_classify
from app.services.req_monitor.section_diff import diff_delivery_documents
from app.services.req_monitor.storage import (
    get_blob_storage,
    make_version_key,
    sha256_bytes,
)
from app.services.req_monitor.unpack import unpack_archive

STAGE_ORDER = (
    "DETECTED",
    "STABILIZING",
    "DOWNLOADING",
    "CONVERTING",
    "DIFFING",
    "MAPPING",
    "SYNTHESIZING",
    "CLASSIFYING",
    "SYNCING",
    "DONE",
)

_EXECUTOR = ThreadPoolExecutor(max_workers=config.REQ_MONITOR_MAX_CONCURRENT, thread_name_prefix="reqmon")
_SEMAPHORE = threading.BoundedSemaphore(config.REQ_MONITOR_MAX_CONCURRENT)
_LOCK = threading.Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _append_logs(delivery: MonitorDelivery, new_logs: list[str]) -> None:
    if not new_logs:
        return
    try:
        logs = json.loads(delivery.parse_logs_json or "[]")
        if not isinstance(logs, list):
            logs = []
    except (json.JSONDecodeError, TypeError):
        logs = []
    logs.extend(new_logs)
    delivery.parse_logs_json = json.dumps(logs[-200:], ensure_ascii=False)


def _record_metric(delivery: MonitorDelivery, stage: str, elapsed_ms: int) -> None:
    try:
        metrics = json.loads(delivery.stage_metrics_json or "{}")
        if not isinstance(metrics, dict):
            metrics = {}
    except (json.JSONDecodeError, TypeError):
        metrics = {}
    metrics[stage] = elapsed_ms
    delivery.stage_metrics_json = json.dumps(metrics, ensure_ascii=False)


def select_base_delivery(
    session: Session,
    *,
    project_id: int,
    version: str,
    exclude_delivery_id: int | None = None,
) -> MonitorDelivery | None:
    candidates = list(
        session.exec(
            select(MonitorDelivery).where(
                MonitorDelivery.project_id == project_id,
                MonitorDelivery.status == "DONE",
            )
        ).all()
    )
    target_key = semantic_version_key(version)
    lower: list[tuple[tuple[int, ...], int, MonitorDelivery]] = []
    for cand in candidates:
        if exclude_delivery_id is not None and cand.id == exclude_delivery_id:
            continue
        c_key = semantic_version_key(cand.version)
        if c_key < target_key or (c_key == target_key and cand.version != version):
            lower.append((c_key, int(cand.id or 0), cand))
    if not lower:
        return None
    lower.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return lower[0][2]


def _clear_stage_artifacts(session: Session, delivery_id: int, from_stage: str) -> None:
    idx = STAGE_ORDER.index(from_stage) if from_stage in STAGE_ORDER else 2
    if idx <= STAGE_ORDER.index("CONVERTING"):
        snaps = list(
            session.exec(
                select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery_id)
            ).all()
        )
        snap_ids = [int(s.id) for s in snaps if s.id is not None]
        if snap_ids:
            for lnk in session.exec(
                select(MonitorReqChangeLink).where(MonitorReqChangeLink.snapshot_id.in_(snap_ids))
            ).all():
                session.delete(lnk)
            for lnk in session.exec(
                select(MonitorReqSectionLink).where(MonitorReqSectionLink.snapshot_id.in_(snap_ids))
            ).all():
                session.delete(lnk)
        for s in snaps:
            session.delete(s)
        for u in session.exec(select(MonitorChangeUnit).where(MonitorChangeUnit.delivery_id == delivery_id)).all():
            session.delete(u)
        for sec in session.exec(select(MonitorDocSection).where(MonitorDocSection.delivery_id == delivery_id)).all():
            session.delete(sec)
        for doc in session.exec(select(MonitorDocument).where(MonitorDocument.delivery_id == delivery_id)).all():
            session.delete(doc)
        for mi in session.exec(select(MonitorManifestItem).where(MonitorManifestItem.delivery_id == delivery_id)).all():
            session.delete(mi)
    elif idx <= STAGE_ORDER.index("DIFFING"):
        snaps = list(
            session.exec(
                select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery_id)
            ).all()
        )
        snap_ids = [int(s.id) for s in snaps if s.id is not None]
        if snap_ids:
            for lnk in session.exec(
                select(MonitorReqChangeLink).where(MonitorReqChangeLink.snapshot_id.in_(snap_ids))
            ).all():
                session.delete(lnk)
            for lnk in session.exec(
                select(MonitorReqSectionLink).where(MonitorReqSectionLink.snapshot_id.in_(snap_ids))
            ).all():
                session.delete(lnk)
        for s in snaps:
            session.delete(s)
        for u in session.exec(select(MonitorChangeUnit).where(MonitorChangeUnit.delivery_id == delivery_id)).all():
            session.delete(u)
    elif idx <= STAGE_ORDER.index("CLASSIFYING"):
        snaps = list(
            session.exec(
                select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery_id)
            ).all()
        )
        snap_ids = [int(s.id) for s in snaps if s.id is not None]
        if snap_ids:
            for lnk in session.exec(
                select(MonitorReqChangeLink).where(MonitorReqChangeLink.snapshot_id.in_(snap_ids))
            ).all():
                session.delete(lnk)
            for lnk in session.exec(
                select(MonitorReqSectionLink).where(MonitorReqSectionLink.snapshot_id.in_(snap_ids))
            ).all():
                session.delete(lnk)
        for s in snaps:
            session.delete(s)
    session.commit()


def _sync_delivery_to_platform(
    session: Session,
    *,
    delivery: MonitorDelivery,
    config_row: MonitorConfig | None,
) -> list[str]:
    logs: list[str] = []
    now = _utcnow()
    ext_version_key = f"{delivery.trigger_source}:{delivery.project_id}:{delivery.version}"

    version_row = session.exec(
        select(DeliveryVersion).where(
            DeliveryVersion.project_id == delivery.project_id,
            DeliveryVersion.external_key == ext_version_key,
        )
    ).first()
    if version_row is None and delivery.platform_version_id:
        version_row = session.get(DeliveryVersion, delivery.platform_version_id)
    if version_row is None:
        version_row = session.exec(
            select(DeliveryVersion).where(
                DeliveryVersion.project_id == delivery.project_id,
                DeliveryVersion.name == delivery.version,
            )
        ).first()

    if version_row is None:
        version_row = DeliveryVersion(
            project_id=delivery.project_id,
            name=delivery.version,
            description=f"需求监控自动同步版本（来源：{delivery.trigger_source}）",
            status="in_progress",
            external_key=ext_version_key,
            source="artifactory" if delivery.trigger_source in {"webhook", "poll"} else "upload",
            monitor_delivery_id=delivery.id,
            created_at=now,
            updated_at=now,
        )
        session.add(version_row)
        session.flush()
    else:
        version_row.monitor_delivery_id = delivery.id
        version_row.updated_at = now
        session.add(version_row)

    delivery.platform_version_id = version_row.id

    snaps = list(
        session.exec(
            select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery.id)
        ).all()
    )
    low_thresh = config_row.low_confidence_threshold if config_row else 0.6
    low_tag = (config_row.low_confidence_tag if config_row else "AI待确认") or "AI待确认"
    jira_base = (config_row.jira_url if config_row else "").strip().rstrip("/")

    # Batch-load existing requirements & section links to avoid N+1
    existing_reqs = {
        r.external_key: r
        for r in session.exec(
            select(Requirement).where(Requirement.version_id == version_row.id)
        ).all()
        if r.external_key
    }
    snap_ids = [int(s.id) for s in snaps if s.id is not None]
    lineages_by_snap: dict[int, list[str]] = {}
    if snap_ids:
        for lnk in session.exec(
            select(MonitorReqSectionLink).where(MonitorReqSectionLink.snapshot_id.in_(snap_ids))
        ).all():
            if lnk.section_lineage_id:
                lineages_by_snap.setdefault(lnk.snapshot_id, []).append(lnk.section_lineage_id)

    counts = {
        "first_import": 0,
        "added": 0,
        "modified": 0,
        "continued": 0,
        "continued_doc_changed": 0,
        "removed": 0,
        "unclaimed": 0,
        "ai_pending_confirm": 0,
    }

    for snap in snaps:
        counts[snap.change_class] = counts.get(snap.change_class, 0) + 1
        try:
            summary = json.loads(snap.summary_json or "{}")
        except (json.JSONDecodeError, TypeError):
            summary = {}

        tags: list[str] = []
        if snap.requirement_type == "bugfix":
            tags.append("缺陷")
        if snap.confidence < low_thresh or snap.evidence_mode in {"fulltext", "jira_only"}:
            tags.append(low_tag)
            counts["ai_pending_confirm"] += 1
        tags = list(dict.fromkeys(tags))

        desc_text = str(summary.get("functional_desc") or summary.get("summary") or snap.title)
        citations = summary.get("citations") if isinstance(summary.get("citations"), list) else []
        gaps = summary.get("gaps") if isinstance(summary.get("gaps"), list) else []

        links_payload = (
            [{"label": snap.jira_key, "url": f"{jira_base}/browse/{snap.jira_key}"}]
            if jira_base
            else []
        )

        req = existing_reqs.get(snap.jira_key)
        snap_source_blocks = (
            dict(summary.get("source_blocks"))
            if isinstance(summary.get("source_blocks"), dict)
            else {}
        )
        if req is not None:
            try:
                existing_sb = json.loads(getattr(req, "source_blocks_json", "{}") or "{}")
            except (json.JSONDecodeError, TypeError):
                existing_sb = {}
            if isinstance(existing_sb, dict) and existing_sb.get("user_supplement"):
                snap_source_blocks["user_supplement"] = existing_sb["user_supplement"]
                snap_source_blocks["user_supplement_updated_at"] = existing_sb.get(
                    "user_supplement_updated_at"
                )
        snap_source_blocks["summary_stale"] = False
        source_blocks_str = json.dumps(snap_source_blocks, ensure_ascii=False)

        if req is None:
            req = Requirement(
                project_id=delivery.project_id,
                version_id=version_row.id,
                external_key=snap.jira_key,
                title=snap.title[:200],
                description=desc_text,
                focus_tags_json=json.dumps(tags, ensure_ascii=False),
                requirement_type=snap.requirement_type,
                status="archived" if snap.change_class == "removed" else "active",
                change_class=snap.change_class,
                confidence=snap.confidence,
                evidence_mode=snap.evidence_mode,
                citations_json=json.dumps(citations, ensure_ascii=False),
                gaps_json=json.dumps(gaps, ensure_ascii=False),
                manual_edited_fields_json="[]",
                extra_json=json.dumps(
                    {
                        "summary": summary.get("summary", ""),
                        "change_points": summary.get("change_points", []),
                        "acceptance_criteria": summary.get("acceptance_criteria", []),
                        "test_focus": summary.get("test_focus", []),
                        "snapshot_id": snap.id,
                        "delivery_id": delivery.id,
                    },
                    ensure_ascii=False,
                ),
                source_blocks_json=source_blocks_str,
                requirement_links_json=json.dumps(
                    [] if snap.requirement_type == "bugfix" else links_payload, ensure_ascii=False
                ),
                defect_links_json=json.dumps(
                    links_payload if snap.requirement_type == "bugfix" else [], ensure_ascii=False
                ),
                created_at=now,
                updated_at=now,
            )
            session.add(req)
            session.flush()
        else:
            try:
                manual = set(json.loads(req.manual_edited_fields_json or "[]"))
            except (json.JSONDecodeError, TypeError):
                manual = set()
            if "title" not in manual:
                req.title = snap.title[:200]
            if "description" not in manual:
                req.description = desc_text
            if "focus_tags" not in manual:
                req.focus_tags_json = json.dumps(tags, ensure_ascii=False)
            if "requirement_type" not in manual:
                req.requirement_type = snap.requirement_type
            req.change_class = snap.change_class
            req.confidence = snap.confidence
            req.evidence_mode = snap.evidence_mode
            req.citations_json = json.dumps(citations, ensure_ascii=False)
            req.gaps_json = json.dumps(gaps, ensure_ascii=False)
            req.extra_json = json.dumps(
                {
                    "summary": summary.get("summary", ""),
                    "change_points": summary.get("change_points", []),
                    "acceptance_criteria": summary.get("acceptance_criteria", []),
                    "test_focus": summary.get("test_focus", []),
                    "snapshot_id": snap.id,
                    "delivery_id": delivery.id,
                },
                ensure_ascii=False,
            )
            req.source_blocks_json = source_blocks_str
            req.updated_at = now
            session.add(req)

        snap.platform_req_id = req.id
        snap.sync_status = "synced"
        snap.updated_at = now
        session.add(snap)

        # Update cross-version baseline
        lineages = list(dict.fromkeys(lineages_by_snap.get(int(snap.id or 0), [])))
        baseline = session.exec(
            select(RequirementBaseline).where(
                RequirementBaseline.project_id == delivery.project_id,
                RequirementBaseline.jira_key == snap.jira_key,
            )
        ).first()
        bl_status = "removed" if snap.change_class == "removed" else "active"
        if baseline is None:
            baseline = RequirementBaseline(
                project_id=delivery.project_id,
                jira_key=snap.jira_key,
                latest_requirement_id=req.id,
                latest_version_id=version_row.id,
                section_lineage_ids_json=json.dumps(lineages, ensure_ascii=False),
                status=bl_status,
                created_at=now,
                updated_at=now,
            )
        else:
            baseline.latest_requirement_id = req.id
            baseline.latest_version_id = version_row.id
            if lineages:
                baseline.section_lineage_ids_json = json.dumps(lineages, ensure_ascii=False)
            baseline.status = bl_status
            baseline.updated_at = now
        session.add(baseline)

    counts["unclaimed"] = len(
        session.exec(
            select(MonitorChangeUnit.id).where(
                MonitorChangeUnit.delivery_id == delivery.id,
                MonitorChangeUnit.is_unclaimed == True,  # noqa: E712
                MonitorChangeUnit.ignored == False,  # noqa: E712
            )
        ).all()
    )
    delivery.summary_counts_json = json.dumps(counts, ensure_ascii=False)
    session.commit()
    logs.append(f"平台同步完成：版本 #{version_row.id}，同步需求 {len(snaps)} 条")
    return logs


def run_delivery_pipeline(
    delivery_id: int,
    *,
    from_stage: str = "DOWNLOADING",
) -> None:
    """Execute the monitor pipeline for ``delivery_id`` inside its own DB session."""
    storage = get_blob_storage()
    with _SEMAPHORE:
        with Session(get_engine()) as session:
            delivery = session.get(MonitorDelivery, delivery_id)
            if delivery is None:
                return
            config_row = session.exec(
                select(MonitorConfig).where(MonitorConfig.project_id == delivery.project_id)
            ).first()

            start_idx = STAGE_ORDER.index(from_stage) if from_stage in STAGE_ORDER else STAGE_ORDER.index("DOWNLOADING")
            current_stage = from_stage
            try:
                _clear_stage_artifacts(session, delivery_id, from_stage)
                delivery = session.get(MonitorDelivery, delivery_id)
                assert delivery is not None

                # Stage: DOWNLOADING (unpack archive & parse manifest)
                if start_idx <= STAGE_ORDER.index("DOWNLOADING"):
                    current_stage = "DOWNLOADING"
                    delivery.status = "DOWNLOADING"
                    delivery.failed_stage = None
                    delivery.error_message = None
                    session.add(delivery)
                    session.commit()
                    t0 = time.monotonic()

                    # Stage 1 IM hook: non-blocking group creation & version-received notice
                    im_ok, im_msg = notify_delivery_received(
                        session, delivery=delivery, config_row=config_row
                    )
                    if im_ok or (config_row and config_row.im_notify_enabled):
                        _append_logs(delivery, [f"[IM] {im_msg}"])

                    archive_bytes: bytes
                    if delivery.archive_key and storage.exists(delivery.archive_key):
                        archive_bytes = storage.get_bytes(delivery.archive_key)
                    elif config_row and config_row.artifactory_url and delivery.archive_filename:
                        archive_bytes = download_artifactory_artifact(
                            artifactory_url=config_row.artifactory_url,
                            repo=config_row.artifactory_repo,
                            rel_path=delivery.archive_filename,
                            token=config_row.artifactory_token,
                        )
                        key = make_version_key(
                            delivery.project_id,
                            delivery.version,
                            "raw",
                            delivery.archive_filename or f"{delivery.version}.zip",
                        )
                        storage.put_bytes(key, archive_bytes)
                        delivery.archive_key = key
                        delivery.sha256 = sha256_bytes(archive_bytes)
                    else:
                        raise ValueError("交付压缩包不存在，无法执行解包")

                    unpacked_files, unpack_logs = unpack_archive(
                        archive_bytes,
                        delivery.archive_filename or "delivery.zip",
                        doc_rules_json=config_row.doc_rules_json if config_row else None,
                    )
                    _append_logs(delivery, unpack_logs)

                    # Store unpacked files and parse manifests
                    for uf in unpacked_files:
                        raw_key = make_version_key(delivery.project_id, delivery.version, "files", uf.doc_identity)
                        storage.put_bytes(raw_key, uf.content)
                        doc_row = MonitorDocument(
                            delivery_id=delivery_id,
                            doc_identity=uf.doc_identity,
                            filename=uf.filename,
                            doc_type=uf.doc_type,
                            sha256=uf.sha256,
                            raw_key=raw_key,
                        )
                        session.add(doc_row)
                        if uf.doc_type == "MANIFEST" and uf.filename.lower().endswith((".csv", ".xlsx")):
                            m_rows, m_logs = parse_manifest(uf.content, uf.filename)
                            _append_logs(delivery, m_logs)
                            for mr in m_rows:
                                session.add(
                                    MonitorManifestItem(
                                        delivery_id=delivery_id,
                                        row_no=mr.row_no,
                                        jira_key=mr.jira_key,
                                        remark=mr.remark,
                                    )
                                )
                    session.commit()

                    # Fetch Jira snapshots if configured and not skipped
                    m_items = list(
                        session.exec(
                            select(MonitorManifestItem).where(MonitorManifestItem.delivery_id == delivery_id)
                        ).all()
                    )
                    if not delivery.skip_jira and config_row and config_row.jira_url and m_items:
                        snaps, j_logs = fetch_jira_issues(
                            jira_url=config_row.jira_url,
                            jira_keys=[m.jira_key for m in m_items],
                            auth_type=config_row.jira_auth_type,
                            email=config_row.jira_email,
                            token=config_row.jira_token,
                            acceptance_field=config_row.jira_acceptance_field,
                        )
                        _append_logs(delivery, j_logs)
                        for m_item in m_items:
                            snap = snaps.get(m_item.jira_key)
                            if snap:
                                m_item.issuetype = str(snap.get("issuetype") or "")
                                m_item.jira_snapshot_json = json.dumps(snap, ensure_ascii=False)
                                session.add(m_item)
                        session.commit()

                    _record_metric(delivery, "DOWNLOADING", int((time.monotonic() - t0) * 1000))

                # Stage: CONVERTING
                if start_idx <= STAGE_ORDER.index("CONVERTING"):
                    current_stage = "CONVERTING"
                    delivery.status = "CONVERTING"
                    session.add(delivery)
                    session.commit()
                    t0 = time.monotonic()

                    docs = list(
                        session.exec(
                            select(MonitorDocument).where(MonitorDocument.delivery_id == delivery_id)
                        ).all()
                    )
                    for doc in docs:
                        if doc.doc_type == "MANIFEST" or not doc.raw_key:
                            continue
                        raw_bytes = storage.get_bytes(doc.raw_key)
                        converted = convert_document_bytes(
                            filename=doc.filename,
                            data=raw_bytes,
                            project_id=delivery.project_id,
                            storage=storage,
                            noise_headings_json=config_row.noise_headings_json if config_row else None,
                        )
                        if converted.markdown_text:
                            md_key = make_version_key(
                                delivery.project_id, delivery.version, "md", f"{doc.doc_identity}.md"
                            )
                            storage.put_bytes(md_key, converted.markdown_text.encode("utf-8"), content_type="text/markdown")
                            doc.md_key = md_key
                        if converted.preview_bytes:
                            prev_key = make_version_key(
                                delivery.project_id, delivery.version, "preview", f"{doc.doc_identity}.pdf"
                            )
                            storage.put_bytes(prev_key, converted.preview_bytes, content_type="application/pdf")
                            doc.preview_key = prev_key
                        doc.revision_rows_json = json.dumps(converted.revision_rows, ensure_ascii=False)
                        doc.audit_warnings_json = json.dumps(converted.warnings, ensure_ascii=False)
                        session.add(doc)
                        session.flush()
                        for sec in converted.sections:
                            session.add(
                                MonitorDocSection(
                                    delivery_id=delivery_id,
                                    document_id=int(doc.id or 0),
                                    section_lineage_id="",
                                    heading_path=sec.heading_path,
                                    numbering=sec.numbering,
                                    title_norm=sec.title_norm,
                                    level=sec.level,
                                    sort_order=sec.sort_order,
                                    content_md=sec.content_md,
                                    content_hash=sec.content_hash,
                                    page_start=sec.page_start,
                                    page_end=sec.page_end,
                                )
                            )
                    session.commit()
                    _record_metric(delivery, "CONVERTING", int((time.monotonic() - t0) * 1000))

                # Stage: DIFFING
                if start_idx <= STAGE_ORDER.index("DIFFING"):
                    current_stage = "DIFFING"
                    delivery.status = "DIFFING"
                    session.add(delivery)
                    session.commit()
                    t0 = time.monotonic()

                    base_delivery: MonitorDelivery | None = None
                    if delivery.base_delivery_id is not None:
                        base_delivery = session.get(MonitorDelivery, delivery.base_delivery_id)
                    else:
                        base_delivery = select_base_delivery(
                            session,
                            project_id=delivery.project_id,
                            version=delivery.version,
                            exclude_delivery_id=delivery.id,
                        )
                        if base_delivery is not None:
                            delivery.base_delivery_id = base_delivery.id
                    sim_thresh = config_row.diff_similarity_threshold if config_row else 0.45
                    diff_logs = diff_delivery_documents(
                        session,
                        delivery=delivery,
                        base_delivery=base_delivery,
                        similarity_threshold=sim_thresh,
                    )
                    _append_logs(delivery, diff_logs)
                    _record_metric(delivery, "DIFFING", int((time.monotonic() - t0) * 1000))

                # Stages: MAPPING -> SYNTHESIZING -> CLASSIFYING
                if start_idx <= STAGE_ORDER.index("CLASSIFYING"):
                    current_stage = "MAPPING"
                    delivery.status = "MAPPING"
                    session.add(delivery)
                    session.commit()
                    t0 = time.monotonic()

                    match_logs = run_matching_synthesis_and_classify(
                        session,
                        delivery=delivery,
                        config_row=config_row,
                    )
                    _append_logs(delivery, match_logs)
                    _record_metric(delivery, "MAPPING_SYNTHESIS", int((time.monotonic() - t0) * 1000))

                # Stage: SYNCING
                current_stage = "SYNCING"
                delivery.status = "SYNCING"
                session.add(delivery)
                session.commit()
                t0 = time.monotonic()

                sync_logs = _sync_delivery_to_platform(session, delivery=delivery, config_row=config_row)
                _append_logs(delivery, sync_logs)
                _record_metric(delivery, "SYNCING", int((time.monotonic() - t0) * 1000))

                # Optional GitLab export
                if config_row and config_row.gitlab_enabled:
                    export_files: dict[str, str] = {}
                    for d in session.exec(select(MonitorDocument).where(MonitorDocument.delivery_id == delivery_id)).all():
                        if d.md_key and storage.exists(d.md_key):
                            export_files[f"docs/{delivery.version}/{d.doc_identity}.md"] = storage.get_bytes(d.md_key).decode("utf-8", errors="replace")
                    ok_gl, msg_gl = export_gitlab_snapshot(
                        gitlab_url=config_row.gitlab_url,
                        project_id_or_path=config_row.gitlab_project_id,
                        token=config_row.gitlab_token,
                        version=delivery.version,
                        files=export_files,
                    )
                    _append_logs(delivery, [msg_gl])

                delivery.status = "DONE"
                delivery.failed_stage = None
                delivery.error_message = None
                delivery.updated_at = _utcnow()
                session.add(delivery)
                session.commit()

                # Stage 2 IM hook: post version analysis summary & clickable URL to group
                im_done_ok, im_done_msg = notify_delivery_completed(
                    session, delivery=delivery, config_row=config_row
                )
                if im_done_ok or (config_row and config_row.im_notify_enabled):
                    _append_logs(delivery, [f"[IM] {im_done_msg}"])
                    session.add(delivery)
                    session.commit()

                if config_row and config_row.notify_webhook_url:
                    try:
                        summary_counts = json.loads(delivery.summary_counts_json or "{}")
                    except json.JSONDecodeError:
                        summary_counts = {}
                    send_monitor_notification(
                        webhook_url=config_row.notify_webhook_url,
                        version=delivery.version,
                        status="DONE",
                        summary_counts=summary_counts,
                    )
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                failed_row = session.get(MonitorDelivery, delivery_id)
                if failed_row is not None:
                    failed_row.status = "FAILED"
                    failed_row.failed_stage = current_stage
                    failed_row.error_message = str(exc)
                    failed_row.updated_at = _utcnow()
                    _append_logs(failed_row, [f"[{current_stage}] 失败: {exc}"])
                    session.add(failed_row)
                    session.commit()


def schedule_delivery_pipeline(delivery_id: int, *, from_stage: str = "DOWNLOADING", wait: bool = False) -> None:
    if wait:
        run_delivery_pipeline(delivery_id, from_stage=from_stage)
        return
    _EXECUTOR.submit(run_delivery_pipeline, delivery_id, from_stage=from_stage)


def recover_monitor_deliveries() -> None:
    """Resume any interrupted monitor pipelines when the server restarts."""
    busy_statuses = ("DOWNLOADING", "CONVERTING", "DIFFING", "MAPPING", "SYNTHESIZING", "CLASSIFYING", "SYNCING")
    with Session(get_engine()) as session:
        rows = list(
            session.exec(
                select(MonitorDelivery).where(col(MonitorDelivery.status).in_(busy_statuses))
            ).all()
        )
        for row in rows:
            stage = row.status if row.status in STAGE_ORDER else "DOWNLOADING"
            schedule_delivery_pipeline(int(row.id or 0), from_stage=stage, wait=False)
