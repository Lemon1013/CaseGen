"""Cross-version document identity, two-round section alignment, diff & revision audit."""

from __future__ import annotations

import difflib
import json
import re
import uuid
from typing import Iterable

from sqlmodel import Session, select

from app.models.req_monitor import (
    MonitorChangeUnit,
    MonitorDelivery,
    MonitorDocSection,
    MonitorDocument,
)
from app.services.req_monitor.section_index import tokenize_mixed

_TRIVIAL_STRIP_RE = re.compile(r"[\s\.,;:!?\-—_()（）【】\[\]\"'‘’“”，。：；！？、]+")
_DATE_ONLY_RE = re.compile(r"\b20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\b")


def _new_lineage_id() -> str:
    return f"sec_{uuid.uuid4().hex[:8]}"


def _jaccard_similarity(a: str, b: str) -> float:
    ta = set(tokenize_mixed(a))
    tb = set(tokenize_mixed(b))
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _is_substantive_change(old_text: str, new_text: str) -> bool:
    norm_old = _TRIVIAL_STRIP_RE.sub("", _DATE_ONLY_RE.sub("", old_text or ""))
    norm_new = _TRIVIAL_STRIP_RE.sub("", _DATE_ONLY_RE.sub("", new_text or ""))
    return norm_old != norm_new


def _paragraph_diff(old_text: str, new_text: str) -> str:
    old_lines = (old_text or "").splitlines()
    new_lines = (new_text or "").splitlines()
    diff = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile="previous",
            tofile="current",
            lineterm="",
            n=2,
        )
    )
    return "\n".join(diff)


def compute_added_revisions(
    current_rows: list[dict[str, str]],
    base_rows: list[dict[str, str]],
) -> list[dict[str, str]]:
    if not current_rows:
        return []
    if not base_rows:
        return current_rows
    base_sigs = {json.dumps(r, sort_keys=True, ensure_ascii=False) for r in base_rows}
    return [
        r
        for r in current_rows
        if json.dumps(r, sort_keys=True, ensure_ascii=False) not in base_sigs
    ]


def _parse_json_list(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _audit_revisions_against_units(
    added_revisions: list[dict[str, str]],
    units: Iterable[MonitorChangeUnit],
) -> list[str]:
    warnings: list[str] = []
    substantive_units = [u for u in units if u.substantive]
    if added_revisions and not substantive_units:
        warnings.append("修订记录表有新增条目，但正文 diff 未检测到实质性改动")
    if substantive_units and not added_revisions:
        warnings.append(f"正文 diff 检出 {len(substantive_units)} 处实质改动，但修订记录表未见对应新增记录")
    return warnings


def diff_delivery_documents(
    session: Session,
    *,
    delivery: MonitorDelivery,
    base_delivery: MonitorDelivery | None,
    similarity_threshold: float = 0.45,
) -> list[str]:
    """Align sections & compute ChangeUnits against ``base_delivery`` (or fulltext baseline)."""
    logs: list[str] = []
    curr_docs = list(
        session.exec(
            select(MonitorDocument).where(MonitorDocument.delivery_id == delivery.id)
        ).all()
    )
    curr_sections_all = list(
        session.exec(
            select(MonitorDocSection)
            .where(MonitorDocSection.delivery_id == delivery.id)
            .order_by(MonitorDocSection.sort_order.asc(), MonitorDocSection.id.asc())
        ).all()
    )
    curr_secs_by_doc: dict[int, list[MonitorDocSection]] = {}
    for sec in curr_sections_all:
        curr_secs_by_doc.setdefault(int(sec.document_id), []).append(sec)

    # First version without baseline -> assign lineage IDs & record added revisions, no diff units.
    if base_delivery is None:
        delivery.evidence_mode = "fulltext"
        for doc in curr_docs:
            if doc.doc_type == "MANIFEST":
                continue
            doc.diff_status = "ADDED"
            rev_rows = _parse_json_list(doc.revision_rows_json)
            doc.added_revisions_json = json.dumps(rev_rows, ensure_ascii=False)
            session.add(doc)
            for sec in curr_secs_by_doc.get(int(doc.id or 0), []):
                if not sec.section_lineage_id:
                    sec.section_lineage_id = _new_lineage_id()
                    session.add(sec)
        session.commit()
        logs.append("首个接入版本：跳过 Diff，已为全部章节生成谱系 ID（全文检索模式）")
        return logs

    delivery.evidence_mode = "diff"
    base_docs = list(
        session.exec(
            select(MonitorDocument).where(MonitorDocument.delivery_id == base_delivery.id)
        ).all()
    )
    base_docs_by_id = {d.doc_identity: d for d in base_docs if d.doc_type != "MANIFEST"}
    base_sections_all = list(
        session.exec(
            select(MonitorDocSection)
            .where(MonitorDocSection.delivery_id == base_delivery.id)
            .order_by(MonitorDocSection.sort_order.asc(), MonitorDocSection.id.asc())
        ).all()
    )
    base_secs_by_doc: dict[int, list[MonitorDocSection]] = {}
    for sec in base_sections_all:
        base_secs_by_doc.setdefault(int(sec.document_id), []).append(sec)

    seen_identities: set[str] = set()
    for doc in curr_docs:
        if doc.doc_type == "MANIFEST":
            continue
        seen_identities.add(doc.doc_identity)
        c_secs = curr_secs_by_doc.get(int(doc.id or 0), [])
        base_doc = base_docs_by_id.get(doc.doc_identity)

        if base_doc is None:
            doc.diff_status = "ADDED"
            rev_rows = _parse_json_list(doc.revision_rows_json)
            doc.added_revisions_json = json.dumps(rev_rows, ensure_ascii=False)
            session.add(doc)
            for sec in c_secs:
                sec.section_lineage_id = sec.section_lineage_id or _new_lineage_id()
                session.add(sec)
                pages = [p for p in (sec.page_start, sec.page_end) if p is not None]
                session.add(
                    MonitorChangeUnit(
                        delivery_id=int(delivery.id or 0),
                        document_id=doc.id,
                        doc_identity=doc.doc_identity,
                        doc_type=doc.doc_type,
                        section_lineage_id=sec.section_lineage_id,
                        heading_path=sec.heading_path,
                        change_type="ADDED",
                        old_section_id=None,
                        new_section_id=sec.id,
                        old_text="",
                        new_text=sec.content_md,
                        diff_text=_paragraph_diff("", sec.content_md),
                        pages_json=json.dumps(pages),
                        substantive=_is_substantive_change("", sec.content_md),
                    )
                )
            continue

        added_revs = compute_added_revisions(
            _parse_json_list(doc.revision_rows_json),
            _parse_json_list(base_doc.revision_rows_json),
        )
        doc.added_revisions_json = json.dumps(added_revs, ensure_ascii=False)
        b_secs = base_secs_by_doc.get(int(base_doc.id or 0), [])

        if doc.sha256 and doc.sha256 == base_doc.sha256:
            doc.diff_status = "UNCHANGED"
            session.add(doc)
            b_by_path = {s.heading_path: s.section_lineage_id for s in b_secs}
            for sec in c_secs:
                sec.section_lineage_id = b_by_path.get(sec.heading_path) or _new_lineage_id()
                session.add(sec)
            continue

        # Round 1: exact unnumbered heading_path match
        matched_pairs: list[tuple[MonitorDocSection, MonitorDocSection]] = []
        used_base_ids: set[int] = set()
        used_curr_ids: set[int] = set()
        base_by_path: dict[str, list[MonitorDocSection]] = {}
        for bs in b_secs:
            base_by_path.setdefault(bs.heading_path, []).append(bs)

        for cs in c_secs:
            pool = [b for b in base_by_path.get(cs.heading_path, []) if int(b.id or 0) not in used_base_ids]
            if pool:
                bs = pool[0]
                matched_pairs.append((bs, cs))
                used_base_ids.add(int(bs.id or 0))
                used_curr_ids.add(int(cs.id or 0))

        # Round 2: greedy similarity match on remaining sections (0.3*title + 0.7*content)
        rem_curr = [cs for cs in c_secs if int(cs.id or 0) not in used_curr_ids]
        rem_base = [bs for bs in b_secs if int(bs.id or 0) not in used_base_ids]
        scored: list[tuple[float, MonitorDocSection, MonitorDocSection]] = []
        for cs in rem_curr:
            for bs in rem_base:
                sim = 0.3 * _jaccard_similarity(cs.title_norm, bs.title_norm) + 0.7 * _jaccard_similarity(
                    cs.content_md, bs.content_md
                )
                if sim >= similarity_threshold:
                    scored.append((sim, bs, cs))
        scored.sort(key=lambda item: item[0], reverse=True)
        for _sim, bs, cs in scored:
            bid = int(bs.id or 0)
            cid = int(cs.id or 0)
            if bid in used_base_ids or cid in used_curr_ids:
                continue
            matched_pairs.append((bs, cs))
            used_base_ids.add(bid)
            used_curr_ids.add(cid)

        doc_units: list[MonitorChangeUnit] = []
        for bs, cs in matched_pairs:
            cs.section_lineage_id = bs.section_lineage_id or _new_lineage_id()
            session.add(cs)
            if bs.content_hash == cs.content_hash:
                continue
            pages = [p for p in (cs.page_start, cs.page_end) if p is not None]
            unit = MonitorChangeUnit(
                delivery_id=int(delivery.id or 0),
                document_id=doc.id,
                doc_identity=doc.doc_identity,
                doc_type=doc.doc_type,
                section_lineage_id=cs.section_lineage_id,
                heading_path=cs.heading_path,
                change_type="MODIFIED",
                old_section_id=bs.id,
                new_section_id=cs.id,
                old_text=bs.content_md,
                new_text=cs.content_md,
                diff_text=_paragraph_diff(bs.content_md, cs.content_md),
                pages_json=json.dumps(pages),
                substantive=_is_substantive_change(bs.content_md, cs.content_md),
            )
            session.add(unit)
            doc_units.append(unit)

        for cs in c_secs:
            if int(cs.id or 0) in used_curr_ids:
                continue
            cs.section_lineage_id = _new_lineage_id()
            session.add(cs)
            pages = [p for p in (cs.page_start, cs.page_end) if p is not None]
            unit = MonitorChangeUnit(
                delivery_id=int(delivery.id or 0),
                document_id=doc.id,
                doc_identity=doc.doc_identity,
                doc_type=doc.doc_type,
                section_lineage_id=cs.section_lineage_id,
                heading_path=cs.heading_path,
                change_type="ADDED",
                old_section_id=None,
                new_section_id=cs.id,
                old_text="",
                new_text=cs.content_md,
                diff_text=_paragraph_diff("", cs.content_md),
                pages_json=json.dumps(pages),
                substantive=_is_substantive_change("", cs.content_md),
            )
            session.add(unit)
            doc_units.append(unit)

        for bs in b_secs:
            if int(bs.id or 0) in used_base_ids:
                continue
            pages = [p for p in (bs.page_start, bs.page_end) if p is not None]
            unit = MonitorChangeUnit(
                delivery_id=int(delivery.id or 0),
                document_id=doc.id,
                doc_identity=doc.doc_identity,
                doc_type=doc.doc_type,
                section_lineage_id=bs.section_lineage_id,
                heading_path=bs.heading_path,
                change_type="DELETED",
                old_section_id=bs.id,
                new_section_id=None,
                old_text=bs.content_md,
                new_text="",
                diff_text=_paragraph_diff(bs.content_md, ""),
                pages_json=json.dumps(pages),
                substantive=_is_substantive_change(bs.content_md, ""),
            )
            session.add(unit)
            doc_units.append(unit)

        doc.diff_status = "MODIFIED" if any(u.substantive for u in doc_units) else "UNCHANGED"
        warnings = _audit_revisions_against_units(added_revs, doc_units)
        doc.audit_warnings_json = json.dumps(warnings, ensure_ascii=False)
        session.add(doc)

    # Deleted documents present in base_delivery but missing in current delivery
    for identity, base_doc in base_docs_by_id.items():
        if identity in seen_identities:
            continue
        deleted_doc = MonitorDocument(
            delivery_id=int(delivery.id or 0),
            doc_identity=identity,
            filename=base_doc.filename,
            doc_type=base_doc.doc_type,
            diff_status="DELETED",
            sha256=base_doc.sha256,
            audit_warnings_json=json.dumps([f"文档 {identity} 在新版本中已被移除"], ensure_ascii=False),
        )
        session.add(deleted_doc)
        session.flush()
        for bs in base_secs_by_doc.get(int(base_doc.id or 0), []):
            session.add(
                MonitorChangeUnit(
                    delivery_id=int(delivery.id or 0),
                    document_id=deleted_doc.id,
                    doc_identity=identity,
                    doc_type=base_doc.doc_type,
                    section_lineage_id=bs.section_lineage_id,
                    heading_path=bs.heading_path,
                    change_type="DELETED",
                    old_section_id=bs.id,
                    new_section_id=None,
                    old_text=bs.content_md,
                    new_text="",
                    diff_text=_paragraph_diff(bs.content_md, ""),
                    pages_json="[]",
                    substantive=_is_substantive_change(bs.content_md, ""),
                )
            )
        logs.append(f"检测到已删除文档: {identity}")

    session.commit()
    total_units = len(
        session.exec(
            select(MonitorChangeUnit.id).where(MonitorChangeUnit.delivery_id == delivery.id)
        ).all()
    )
    logs.append(f"跨版本 Diff 完成：生成变更单元 {total_units} 个")
    return logs
