"""Jira <-> ChangeUnit matching, context enrichment, structured synthesis & version classification."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, col, select

from app.models.entities import ModelConfig, Requirement, RequirementBaseline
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
from app.services.knowledge_providers.service import search_project_knowledge
from app.services.llm import LLMError, chat_completion
from app.services.req_monitor.prompts import (
    MATCH_CONFIRM_SYSTEM_PROMPT,
    SYNTHESIZE_DEFECT_SYSTEM_PROMPT,
    SYNTHESIZE_REQUIREMENT_SYSTEM_PROMPT,
)
from app.services.req_monitor.section_index import IndexCandidate, get_section_index

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL | re.IGNORECASE)
_URL_REDACT_RE = re.compile(r"https?://[^\s\)\"']+", re.IGNORECASE)
_CONTEXT_BUDGET_CHARS = 8000


def _redact_url(text: str) -> str:
    return _URL_REDACT_RE.sub("<gateway>", text or "")


def _extract_json(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    m = _JSON_FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _get_default_model(session: Session) -> ModelConfig | None:
    row = session.exec(
        select(ModelConfig)
        .where(ModelConfig.is_default == True)  # noqa: E712
        .order_by(col(ModelConfig.id).desc())
    ).first()
    if row is not None:
        return row
    return session.exec(select(ModelConfig).order_by(col(ModelConfig.id).desc())).first()


def _call_llm_json(
    model_cfg: ModelConfig,
    system_prompt: str,
    user_payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    protocol = (getattr(model_cfg, "protocol", None) or "chat_completions").strip() or "chat_completions"
    thinking_flag: bool | None = (
        False
        if (protocol != "responses" and (model_cfg.model_name or "").lower().startswith("deepseek-v4-"))
        else None
    )
    try:
        content, _usage = chat_completion(
            base_url=model_cfg.base_url,
            api_key=model_cfg.api_key,
            model=model_cfg.model_name,
            protocol=protocol,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            temperature=0.1,
            max_tokens=4096,
            thinking=thinking_flag,
        )
        parsed = _extract_json(content)
        if parsed is None:
            return None, "模型返回内容未包含合法 JSON 对象"
        return parsed, None
    except (LLMError, Exception) as exc:  # noqa: BLE001
        return None, _redact_url(str(exc))[:200] or "LLM 调用异常"


def _normalize_str_list(val: Any, fallback: list[str]) -> list[str]:
    if isinstance(val, str):
        cleaned = val.strip()
        return [cleaned] if cleaned else list(fallback)
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return list(fallback)


def _merge_llm_summary(
    summary_payload: dict[str, Any],
    llm_out: dict[str, Any],
    base_confidence: float,
) -> float:
    """Safely merge LLM JSON output onto deterministic summary without losing citations."""
    det_citations = list(summary_payload.get("citations") or [])
    merged = dict(summary_payload)

    for key in ("title", "summary", "background", "functional_desc"):
        val = llm_out.get(key)
        if isinstance(val, str) and val.strip():
            merged[key] = val.strip()

    for list_key in ("acceptance_criteria", "test_focus", "gaps", "interface_changes", "design_notes"):
        if list_key in llm_out:
            merged[list_key] = _normalize_str_list(
                llm_out.get(list_key),
                list(summary_payload.get(list_key) or []),
            )

    raw_cps = llm_out.get("change_points")
    if isinstance(raw_cps, list) and raw_cps:
        valid_cps = [
            {
                "point": str(cp.get("point") or "").strip(),
                "kind": str(cp.get("kind") or "MODIFIED").strip(),
                "citation": str(cp.get("citation") or "").strip(),
            }
            for cp in raw_cps
            if isinstance(cp, dict) and str(cp.get("point") or "").strip()
        ]
        if valid_cps:
            merged["change_points"] = valid_cps

    # Always preserve deterministic doc/section/page citations when present so UI deep links stay intact.
    merged["citations"] = det_citations if det_citations else []

    confidence = base_confidence
    try:
        if llm_out.get("confidence") is not None:
            confidence = max(0.0, min(1.0, float(llm_out["confidence"])))
    except (TypeError, ValueError):
        pass
    merged["confidence"] = round(confidence, 2)
    summary_payload.clear()
    summary_payload.update(merged)
    return confidence


def _is_defect_item(item: MonitorManifestItem, jira_snap: dict[str, Any]) -> bool:
    issuetype = (jira_snap.get("issuetype") or item.issuetype or "").strip().lower()
    if any(kw in issuetype for kw in ("bug", "defect", "缺陷", "问题")):
        return True
    remark = (item.remark or "").lower()
    if not issuetype and any(kw in remark for kw in ("缺陷", "bug", "修复", "fix")):
        return True
    return False


def _build_query_text(
    item: MonitorManifestItem,
    jira_snap: dict[str, Any],
    added_revisions: list[dict[str, str]],
) -> str:
    parts = [
        item.jira_key,
        str(jira_snap.get("summary") or ""),
        str(jira_snap.get("description") or "")[:1200],
        item.remark or "",
    ]
    for rev in added_revisions:
        rev_text = " ".join(str(v) for v in rev.values() if v)
        if item.jira_key in rev_text or (item.remark and any(w in rev_text for w in item.remark.split()[:3])):
            parts.append(rev_text)
    return "\n".join(p for p in parts if p).strip()


def _parse_pages(raw: str | None) -> list[int]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [int(x) for x in data if isinstance(x, int)]
    except (json.JSONDecodeError, TypeError):
        return []


def _synthesize_deterministic(
    *,
    item: MonitorManifestItem,
    jira_snap: dict[str, Any],
    is_defect: bool,
    matched_units: list[MonitorChangeUnit],
    matched_sections: list[MonitorDocSection],
    context_snippets: list[str],
    evidence_mode: str,
    docs_by_id: dict[int, MonitorDocument],
) -> tuple[dict[str, Any], float]:
    raw_title = str(jira_snap.get("summary") or item.remark or item.jira_key).strip()
    title = raw_title[:200] if raw_title else item.jira_key

    change_points: list[dict[str, str]] = []
    citations: list[dict[str, Any]] = []
    seen_cite: set[tuple[str, str]] = set()
    desc_parts: list[str] = []
    interface_changes: list[str] = []
    design_notes: list[str] = []

    if jira_snap.get("description"):
        desc_parts.append(str(jira_snap["description"]).strip())
    elif item.remark:
        desc_parts.append(item.remark.strip())

    for unit in matched_units:
        doc = docs_by_id.get(int(unit.document_id or 0))
        doc_name = doc.filename if doc else unit.doc_identity
        pages = _parse_pages(unit.pages_json)
        cite_key = (doc_name, unit.heading_path)
        if cite_key not in seen_cite:
            seen_cite.add(cite_key)
            citations.append(
                {
                    "doc": doc_name,
                    "heading_path": unit.heading_path,
                    "pages": pages,
                    "doc_id": unit.document_id,
                    "section_lineage_id": unit.section_lineage_id,
                }
            )
        snippet = (unit.new_text or unit.old_text or "").strip()[:500]
        change_points.append(
            {
                "point": f"[{unit.change_type}] {unit.heading_path}",
                "kind": unit.change_type,
                "citation": f"{doc_name} > {unit.heading_path}",
            }
        )
        if unit.doc_type == "INTERFACE" and snippet:
            interface_changes.append(f"{unit.heading_path}: {snippet[:200]}")
        elif unit.doc_type == "DESIGN" and snippet:
            design_notes.append(f"{unit.heading_path}: {snippet[:200]}")
        elif snippet:
            desc_parts.append(f"### {unit.heading_path}\n{snippet}")

    if not matched_units and matched_sections:
        for sec in matched_sections:
            doc = docs_by_id.get(int(sec.document_id))
            doc_name = doc.filename if doc else ""
            pages = [p for p in (sec.page_start, sec.page_end) if p is not None]
            cite_key = (doc_name, sec.heading_path)
            if cite_key not in seen_cite:
                seen_cite.add(cite_key)
                citations.append(
                    {
                        "doc": doc_name,
                        "heading_path": sec.heading_path,
                        "pages": pages,
                        "doc_id": sec.document_id,
                        "section_lineage_id": sec.section_lineage_id,
                    }
                )
            if sec.content_md:
                desc_parts.append(f"### {sec.heading_path}\n{sec.content_md[:500]}")

    if context_snippets:
        desc_parts.append("### 背景上下文\n" + "\n".join(context_snippets[:3]))

    if is_defect:
        confidence = 0.78 if matched_units or jira_snap.get("description") else 0.52
    elif evidence_mode == "diff" and matched_units:
        confidence = 0.86
    elif evidence_mode == "fulltext" and matched_sections:
        confidence = 0.72
    else:
        confidence = 0.45

    gaps: list[str] = []
    if not matched_units and not matched_sections and not is_defect:
        gaps.append("未在交付文档中检索到明确的变更或需求章节证据")

    acceptance = []
    if jira_snap.get("acceptance_criteria"):
        acceptance.append(str(jira_snap["acceptance_criteria"]))
    elif not is_defect and matched_units:
        acceptance.append(f"验证 {matched_units[0].heading_path} 变更规则与预期一致")
    elif is_defect:
        acceptance.append("验证缺陷现象已修复且周边核心链路回归通过")

    summary_payload = {
        "jira_key": item.jira_key,
        "type": "DEFECT" if is_defect else "REQUIREMENT",
        "title": title,
        "summary": (item.remark or str(jira_snap.get("summary") or title))[:300],
        "background": f"来源单号 {item.jira_key}" + (f"（{item.remark}）" if item.remark else ""),
        "change_points": change_points,
        "functional_desc": "\n\n".join(p for p in desc_parts if p).strip() or title,
        "interface_changes": interface_changes,
        "design_notes": design_notes,
        "acceptance_criteria": acceptance,
        "test_focus": [cp["point"] for cp in change_points[:5]] or [title],
        "citations": citations,
        "confidence": round(confidence, 2),
        "gaps": gaps,
    }
    return summary_payload, confidence


def run_matching_synthesis_and_classify(
    session: Session,
    *,
    delivery: MonitorDelivery,
    config_row: MonitorConfig | None,
) -> list[str]:
    """Run Stages MAPPING -> SYNTHESIZING -> CLASSIFYING for a delivery."""
    logs: list[str] = []
    docs = list(
        session.exec(
            select(MonitorDocument).where(MonitorDocument.delivery_id == delivery.id)
        ).all()
    )
    docs_by_id = {int(d.id or 0): d for d in docs}
    sections = list(
        session.exec(
            select(MonitorDocSection).where(MonitorDocSection.delivery_id == delivery.id)
        ).all()
    )
    sections_by_id = {int(s.id or 0): s for s in sections}
    units = list(
        session.exec(
            select(MonitorChangeUnit).where(
                MonitorChangeUnit.delivery_id == delivery.id,
                MonitorChangeUnit.substantive == True,  # noqa: E712
            )
        ).all()
    )
    units_by_id = {int(u.id or 0): u for u in units}

    manifest_items = list(
        session.exec(
            select(MonitorManifestItem)
            .where(MonitorManifestItem.delivery_id == delivery.id)
            .order_by(MonitorManifestItem.row_no.asc(), MonitorManifestItem.id.asc())
        ).all()
    )

    added_revisions: list[dict[str, str]] = []
    for doc in docs:
        try:
            revs = json.loads(doc.added_revisions_json or "[]")
            if isinstance(revs, list):
                added_revisions.extend(r for r in revs if isinstance(r, dict))
        except (json.JSONDecodeError, TypeError):
            pass

    index = get_section_index()
    unit_candidates = [
        IndexCandidate(
            item_id=int(u.id or 0),
            doc_type=u.doc_type,
            heading_path=u.heading_path,
            text=f"{u.new_text}\n{u.old_text}"[:4000],
            extra_text=u.doc_identity,
        )
        for u in units
    ]
    section_candidates = [
        IndexCandidate(
            item_id=int(s.id or 0),
            doc_type=docs_by_id.get(int(s.document_id)).doc_type if docs_by_id.get(int(s.document_id)) else "REQUIREMENT",
            heading_path=s.heading_path,
            text=s.content_md[:4000],
            extra_text=s.title_norm,
        )
        for s in sections
    ]

    baselines = list(
        session.exec(
            select(RequirementBaseline).where(RequirementBaseline.project_id == delivery.project_id)
        ).all()
    )
    baseline_by_key = {b.jira_key: b for b in baselines}

    # Pre-load persisted user_supplement from existing requirements (current version first, then baseline)
    user_supp_by_key: dict[str, tuple[str, str | None]] = {}
    if delivery.platform_version_id is not None:
        for req_row in session.exec(
            select(Requirement).where(Requirement.version_id == delivery.platform_version_id)
        ).all():
            if not req_row.external_key:
                continue
            try:
                sb = json.loads(getattr(req_row, "source_blocks_json", "{}") or "{}")
            except (json.JSONDecodeError, TypeError):
                sb = {}
            if isinstance(sb, dict) and str(sb.get("user_supplement") or "").strip():
                user_supp_by_key[req_row.external_key] = (
                    str(sb.get("user_supplement") or "").strip(),
                    sb.get("user_supplement_updated_at"),
                )
    for b in baselines:
        if b.jira_key in user_supp_by_key or not b.latest_requirement_id:
            continue
        b_req = session.get(Requirement, b.latest_requirement_id)
        if b_req is None:
            continue
        try:
            sb = json.loads(getattr(b_req, "source_blocks_json", "{}") or "{}")
        except (json.JSONDecodeError, TypeError):
            sb = {}
        if isinstance(sb, dict) and str(sb.get("user_supplement") or "").strip():
            user_supp_by_key[b.jira_key] = (
                str(sb.get("user_supplement") or "").strip(),
                sb.get("user_supplement_updated_at"),
            )

    model_cfg = _get_default_model(session) if delivery.use_llm else None
    if delivery.use_llm and model_cfg is None:
        logs.append("已开启 LLM 但未找到可用模型配置，已回退离线规则模式")
    llm_stats = {"confirm_ok": 0, "confirm_fail": 0, "synth_ok": 0, "synth_fail": 0}
    first_llm_error: str | None = None
    top_k = config_row.first_version_top_k if config_row else 10
    removed_statuses = {"won't do", "rejected", "cancelled"}
    if config_row and config_row.jira_removed_statuses_json:
        try:
            parsed_rs = json.loads(config_row.jira_removed_statuses_json)
            if isinstance(parsed_rs, list) and parsed_rs:
                removed_statuses = {str(x).strip().lower() for x in parsed_rs if x}
        except (json.JSONDecodeError, TypeError):
            pass

    claimed_unit_ids: set[int] = set()
    claimed_lineage_ids: set[str] = set()
    manifest_keys = {item.jira_key for item in manifest_items}

    for item in manifest_items:
        try:
            jira_snap = json.loads(item.jira_snapshot_json or "{}")
            if not isinstance(jira_snap, dict):
                jira_snap = {}
        except (json.JSONDecodeError, TypeError):
            jira_snap = {}

        is_defect = _is_defect_item(item, jira_snap)
        req_type = "bugfix" if is_defect else "feature"
        query_text = _build_query_text(item, jira_snap, added_revisions)

        matched_units: list[MonitorChangeUnit] = []
        matched_sections: list[MonitorDocSection] = []
        item_evidence_mode = delivery.evidence_mode

        # Recall across REQUIREMENT, INTERFACE, DESIGN
        if delivery.evidence_mode == "diff" and unit_candidates:
            hits = []
            for dtype in ("REQUIREMENT", "INTERFACE", "DESIGN"):
                hits.extend(index.search(query_text, unit_candidates, top_k=5, doc_types=[dtype]))
            if not hits:
                hits = index.search(query_text, unit_candidates, top_k=top_k)

            # Optional LLM confirmation when model available
            llm_relations: dict[int, tuple[str, str]] = {}
            if model_cfg is not None and hits:
                cand_payload = [
                    {
                        "change_unit_id": h.item_id,
                        "heading_path": units_by_id[h.item_id].heading_path,
                        "change_type": units_by_id[h.item_id].change_type,
                        "snippet": (units_by_id[h.item_id].new_text or units_by_id[h.item_id].old_text)[:600],
                    }
                    for h in hits[:8]
                    if h.item_id in units_by_id
                ]
                confirmed, confirm_err = _call_llm_json(
                    model_cfg,
                    MATCH_CONFIRM_SYSTEM_PROMPT,
                    {"jira_key": item.jira_key, "query": query_text[:1500], "candidates": cand_payload},
                )
                if confirmed and isinstance(confirmed.get("judgments"), list):
                    llm_stats["confirm_ok"] += 1
                    for j in confirmed["judgments"]:
                        if isinstance(j, dict) and j.get("change_unit_id") is not None:
                            try:
                                cu_id = int(j["change_unit_id"])
                            except (TypeError, ValueError):
                                continue
                            rel = str(j.get("relation") or "RELATED").upper()
                            llm_relations[cu_id] = (rel, str(j.get("reason") or ""))
                else:
                    llm_stats["confirm_fail"] += 1
                    if first_llm_error is None and confirm_err:
                        first_llm_error = confirm_err

            for h in hits[:8]:
                u = units_by_id.get(h.item_id)
                if u is None:
                    continue
                rel = llm_relations.get(h.item_id, ("IMPLEMENTS" if h.score >= 0.2 else "RELATED", ""))[0]
                if rel != "UNRELATED":
                    matched_units.append(u)
                    claimed_unit_ids.add(int(u.id or 0))
                    if u.section_lineage_id:
                        claimed_lineage_ids.add(u.section_lineage_id)

        # Fallback to fulltext sections when no diff match (or first version)
        if not matched_units and section_candidates:
            if delivery.evidence_mode == "diff" and not is_defect:
                item_evidence_mode = "fulltext"
            sec_hits = index.search(query_text, section_candidates, top_k=min(5, top_k))
            for h in sec_hits:
                sec = sections_by_id.get(h.item_id)
                if sec is not None:
                    matched_sections.append(sec)
                    if sec.section_lineage_id:
                        claimed_lineage_ids.add(sec.section_lineage_id)

        if is_defect and not matched_units and not matched_sections:
            item_evidence_mode = "jira_only"

        # Context enrichment from non-matched sections + optional project external knowledge
        matched_sec_ids = {int(s.id or 0) for s in matched_sections} | {
            int(u.new_section_id) for u in matched_units if u.new_section_id
        }
        remaining_cands = [c for c in section_candidates if c.item_id not in matched_sec_ids]
        ctx_snippets: list[str] = []
        used_chars = 0
        for h in index.search(query_text, remaining_cands, top_k=3):
            sec = sections_by_id.get(h.item_id)
            if sec is not None and used_chars < _CONTEXT_BUDGET_CHARS:
                piece = f"- {sec.heading_path}: {sec.content_md[:600]}"
                ctx_snippets.append(piece)
                used_chars += len(piece)

        kb_items_block: list[dict[str, Any]] = []
        try:
            kb_res = search_project_knowledge(session, delivery.project_id, query_text[:300], top_k=3)
            for hit in kb_res.hits:
                kb_items_block.append(
                    {
                        "title": str(getattr(hit, "title", "") or "")[:300],
                        "source_name": str(
                            getattr(hit, "source_name", "")
                            or getattr(hit, "provider_name", "")
                            or "外部知识库"
                        )[:200],
                        "snippet": str(getattr(hit, "snippet", "") or "")[:600],
                        "score": (
                            round(float(hit.score), 3)
                            if getattr(hit, "score", None) is not None
                            else None
                        ),
                        "path": str(
                            getattr(hit, "path", "") or getattr(hit, "file_path", "") or ""
                        )[:500],
                    }
                )
                if used_chars >= _CONTEXT_BUDGET_CHARS:
                    continue
                piece = f"- [外部知识库:{hit.title}] {hit.snippet[:400]}"
                ctx_snippets.append(piece)
                used_chars += len(piece)
        except Exception:  # noqa: BLE001
            pass

        # Build the 4 independent structured source blocks for both LLM synthesis & UI drill-down
        now_iso = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        jira_content_block = {
            "jira_key": item.jira_key,
            "summary": str(jira_snap.get("summary") or "").strip(),
            "description": str(jira_snap.get("description") or "").strip(),
            "acceptance_criteria": str(jira_snap.get("acceptance_criteria") or "").strip(),
            "issuetype": str(
                jira_snap.get("issuetype") or item.issuetype or ("Bug" if is_defect else "Story")
            ).strip(),
            "status": str(jira_snap.get("status") or "").strip(),
            "remark": (item.remark or "").strip(),
            "updated_at": now_iso,
        }

        diff_items_block: list[dict[str, Any]] = []
        for u in matched_units:
            doc = docs_by_id.get(int(u.document_id or 0))
            diff_items_block.append(
                {
                    "doc": doc.filename if doc else u.doc_identity,
                    "doc_type": u.doc_type,
                    "heading_path": u.heading_path,
                    "change_type": u.change_type,
                    "content_snippet": (u.new_text or u.old_text or "").strip()[:1500],
                    "diff_text": (u.diff_text or "").strip()[:1500],
                    "pages": _parse_pages(u.pages_json),
                    "doc_id": u.document_id,
                    "section_lineage_id": u.section_lineage_id,
                    "change_unit_id": u.id,
                }
            )
        if not diff_items_block and matched_sections:
            for sec in matched_sections:
                doc = docs_by_id.get(int(sec.document_id))
                diff_items_block.append(
                    {
                        "doc": doc.filename if doc else "",
                        "doc_type": doc.doc_type if doc else "REQUIREMENT",
                        "heading_path": sec.heading_path,
                        "change_type": "FULLTEXT",
                        "content_snippet": (sec.content_md or "").strip()[:1500],
                        "diff_text": "",
                        "pages": [p for p in (sec.page_start, sec.page_end) if p is not None],
                        "doc_id": sec.document_id,
                        "section_lineage_id": sec.section_lineage_id,
                        "change_unit_id": None,
                    }
                )

        user_supp_text, user_supp_updated_at = user_supp_by_key.get(item.jira_key, ("", None))

        summary_payload, confidence = _synthesize_deterministic(
            item=item,
            jira_snap=jira_snap,
            is_defect=is_defect,
            matched_units=matched_units,
            matched_sections=matched_sections,
            context_snippets=ctx_snippets,
            evidence_mode=item_evidence_mode,
            docs_by_id=docs_by_id,
        )
        if model_cfg is not None:
            sys_prompt = (
                SYNTHESIZE_DEFECT_SYSTEM_PROMPT if is_defect else SYNTHESIZE_REQUIREMENT_SYSTEM_PROMPT
            )
            llm_out, synth_err = _call_llm_json(
                model_cfg,
                sys_prompt,
                {
                    "jira_key": item.jira_key,
                    "remark": item.remark,
                    "jira": jira_snap,
                    "jira_content": jira_content_block,
                    "matched_changes": [
                        {
                            "doc": d["doc"],
                            "doc_type": d["doc_type"],
                            "heading_path": d["heading_path"],
                            "change_type": d["change_type"],
                            "content_snippet": d["content_snippet"][:900],
                            "diff_text": d["diff_text"][:600],
                        }
                        for d in diff_items_block[:8]
                    ],
                    "kb_items": kb_items_block[:5],
                    "user_supplement": user_supp_text,
                    "context": ctx_snippets,
                },
            )
            if llm_out and llm_out.get("title"):
                llm_stats["synth_ok"] += 1
                confidence = _merge_llm_summary(summary_payload, llm_out, confidence)
            else:
                llm_stats["synth_fail"] += 1
                if first_llm_error is None and synth_err:
                    first_llm_error = synth_err

        summary_payload["source_blocks"] = {
            "jira_content": jira_content_block,
            "diff_items": diff_items_block,
            "kb_items": kb_items_block,
            "user_supplement": user_supp_text,
            "user_supplement_updated_at": user_supp_updated_at,
            "summary_stale": False,
        }

        # Version comparison classification
        baseline = baseline_by_key.get(item.jira_key)
        jira_status = str(jira_snap.get("status") or "").strip().lower()
        if delivery.base_delivery_id is None:
            change_class = "first_import"
        elif jira_status in removed_statuses:
            change_class = "removed"
        elif baseline is not None:
            change_class = "modified"
        else:
            change_class = "added"

        snap = MonitorReqSnapshot(
            delivery_id=int(delivery.id or 0),
            project_id=delivery.project_id,
            jira_key=item.jira_key,
            issuetype=str(jira_snap.get("issuetype") or item.issuetype or ("Bug" if is_defect else "Story")),
            requirement_type=req_type,
            title=str(summary_payload.get("title") or item.jira_key)[:200],
            summary_json=json.dumps(summary_payload, ensure_ascii=False),
            confidence=confidence,
            evidence_mode=item_evidence_mode,
            change_class=change_class,
        )
        session.add(snap)
        session.flush()

        for u in matched_units:
            session.add(
                MonitorReqChangeLink(
                    snapshot_id=int(snap.id or 0),
                    change_unit_id=int(u.id or 0),
                    relation="IMPLEMENTS",
                    score=confidence,
                    reason="变更单元文本与需求匹配",
                )
            )
        linked_secs = set()
        for u in matched_units:
            if u.new_section_id and u.new_section_id not in linked_secs:
                linked_secs.add(u.new_section_id)
                session.add(
                    MonitorReqSectionLink(
                        snapshot_id=int(snap.id or 0),
                        section_id=u.new_section_id,
                        section_lineage_id=u.section_lineage_id,
                        role="PRIMARY",
                    )
                )
        for sec in matched_sections:
            if sec.id and sec.id not in linked_secs:
                linked_secs.add(sec.id)
                session.add(
                    MonitorReqSectionLink(
                        snapshot_id=int(snap.id or 0),
                        section_id=sec.id,
                        section_lineage_id=sec.section_lineage_id,
                        role="PRIMARY",
                    )
                )

    # Carry forward baseline requirements absent from current manifest (continued / continued_doc_changed / removed)
    if delivery.base_delivery_id is not None:
        deleted_lineages = {u.section_lineage_id for u in units if u.change_type == "DELETED"}
        modified_lineages = {u.section_lineage_id for u in units if u.change_type == "MODIFIED"}
        for jira_key, base in baseline_by_key.items():
            if jira_key in manifest_keys or base.status == "removed":
                continue
            try:
                base_lineages = set(json.loads(base.section_lineage_ids_json or "[]"))
            except (json.JSONDecodeError, TypeError):
                base_lineages = set()

            if base_lineages and base_lineages.issubset(deleted_lineages):
                c_class = "removed"
            elif base_lineages & modified_lineages and not (base_lineages & claimed_lineage_ids):
                c_class = "continued_doc_changed"
            else:
                c_class = "continued"

            prev_req_title = jira_key
            prev_req_type = "feature"
            if base.latest_requirement_id:
                prev_req = session.get(Requirement, base.latest_requirement_id)
                if prev_req is not None:
                    prev_req_title = prev_req.title
                    prev_req_type = prev_req.requirement_type or "feature"

            session.add(
                MonitorReqSnapshot(
                    delivery_id=int(delivery.id or 0),
                    project_id=delivery.project_id,
                    jira_key=jira_key,
                    issuetype="Bug" if prev_req_type == "bugfix" else "Story",
                    requirement_type=prev_req_type,
                    title=prev_req_title,
                    summary_json=json.dumps(
                        {
                            "jira_key": jira_key,
                            "title": prev_req_title,
                            "summary": "继承自历史基线",
                            "functional_desc": "本版本增量清单未包含该单号，按历史基线延续/比对。",
                            "confidence": 0.9,
                            "gaps": [],
                            "citations": [],
                        },
                        ensure_ascii=False,
                    ),
                    confidence=0.9,
                    evidence_mode="diff",
                    change_class=c_class,
                )
            )

    # Mark unclaimed substantive change units
    unclaimed_count = 0
    for u in units:
        is_unclaimed = int(u.id or 0) not in claimed_unit_ids
        u.is_unclaimed = is_unclaimed
        if is_unclaimed:
            unclaimed_count += 1
        session.add(u)

    if model_cfg is not None:
        llm_msg = (
            f"LLM 执行汇总（模型 {model_cfg.name}）：关联确认成功 {llm_stats['confirm_ok']} 次"
            f"/降级 {llm_stats['confirm_fail']} 次，结构化汇总成功 {llm_stats['synth_ok']} 次"
            f"/降级 {llm_stats['synth_fail']} 次"
        )
        if first_llm_error:
            llm_msg += f"；首条降级原因：{first_llm_error}"
        logs.append(llm_msg)

    session.commit()
    logs.append(f"匹配与对比完成：清单处理 {len(manifest_items)} 条，未关联实质变更 {unclaimed_count} 处")
    return logs
