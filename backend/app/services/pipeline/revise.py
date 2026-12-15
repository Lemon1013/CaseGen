"""Revise selected review findings against the exact draft that was reviewed."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

from sqlmodel import Session, col, select

from app import config
from app.models.entities import CaseDraft, GenerationTask, Requirement, ReviewResult, TaskRetrievalCheckpoint
from app.services.case_management import CASE_HEADING_RE, CaseDraftParseError, split_case_draft
from app.services.pipeline.common import (
    ChatFn,
    _fail_task,
    _latest_review,
    _latest_test_point_checkpoint,
    _next_draft_version,
    _resolve_generate_prompt,
    _resolve_model,
    _set_status,
    invoke_chat,
)
from app.services.pipeline.context import (
    _all_task_citations_text,
    _append_supplemental_context,
    _build_gap_fill_messages,
    _case_output_sections,
    _case_rejection_reason,
    _filter_and_normalize_gap_fill_chunk,
    _link_draft_to_test_points,
    _revision_context,
    _strip_case_output,
    _summarize_generated_chunk,
)
from app.services.task_events import append_event
from app.services.task_locks import task_locks
from app.services.test_points import current_points

_CASE_REFERENCE = re.compile(r"\b(?:TC|TS)-[A-Za-z0-9][A-Za-z0-9_.-]*\b", re.I | re.ASCII)


def resolve_review_selection(
    session: Session,
    task_id: int,
    *,
    review_id: int | None,
    selected_issue_indices: list[int] | None,
    selected_missing_indices: list[int] | None,
    extra_instruction: str,
) -> tuple[ReviewResult, CaseDraft, list[str], list[str]]:
    review = session.get(ReviewResult, review_id) if review_id is not None else _latest_review(session, task_id)
    if review is None or review.task_id != task_id:
        raise ValueError("未找到此任务的评审记录")
    draft = session.get(CaseDraft, review.draft_id)
    if draft is None or draft.task_id != task_id:
        raise ValueError("未找到此评审对应的草稿")
    payload = json.loads(review.payload_json or "{}")
    if not isinstance(payload, dict):
        raise ValueError("评审记录格式无效")

    def select_items(field: str, indices: list[int] | None) -> list[str]:
        values = payload.get(field) or []
        if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
            raise ValueError("评审意见格式无效")
        if indices is None:
            if field == "issues":
                preferred = [value for value in values if value.lstrip().startswith(("[严重]", "[一般]"))]
                return preferred or values
            return values
        if any(index < 0 or index >= len(values) for index in indices):
            raise ValueError("评审意见索引超出范围")
        return [values[index] for index in dict.fromkeys(indices)]

    issues = select_items("issues", selected_issue_indices)
    missing = select_items("missing_scenarios", selected_missing_indices)
    if not any(item.strip() for item in [*issues, *missing, extra_instruction]):
        raise ValueError("请至少选择一项评审意见或填写修订说明")
    return review, draft, issues, missing


def _case_spans(markdown: str, sections: list[dict[str, Any]]) -> dict[str, tuple[int, int]]:
    """Locate replaceable content without consuming the original separators."""
    headings = list(CASE_HEADING_RE.finditer(markdown))
    starts = [heading.start() for heading in headings] or [len(markdown) - len(markdown.lstrip())]
    ends = starts[1:] + [len(markdown)]
    return {
        section["case_key"].casefold(): (start, start + len(markdown[start:end].rstrip()))
        for section, start, end in zip(sections, starts, ends)
    }


def run_revise_from_review(
    session: Session,
    task_id: int,
    chat_fn: ChatFn | None = None,
    *,
    review_id: int | None = None,
    selected_issue_indices: list[int] | None = None,
    selected_missing_indices: list[int] | None = None,
    extra_instruction: str = "",
) -> GenerationTask:
    task = session.get(GenerationTask, task_id)
    if task is None or task.status not in {"reviewed", "failed", "revising"}:
        raise ValueError("任务当前无法发起定向修订")
    review, base_draft, issues, missing = resolve_review_selection(
        session, task_id, review_id=review_id, selected_issue_indices=selected_issue_indices,
        selected_missing_indices=selected_missing_indices, extra_instruction=extra_instruction,
    )
    if task.status != "revising":
        _set_status(task, "revising")
        task.error_message = None
        session.add(task)
        append_event(session, task_id, "revise", "开始定向修订草稿")
        session.commit()
    started_at = task.updated_at
    modified: dict[str, str] = {}
    added_keys: list[str] = []
    skipped: dict[str, str] = {}
    detail: dict[str, Any] = {"review_id": review.id, "base_draft_id": base_draft.id}

    try:
        requirement = session.get(Requirement, task.requirement_id)
        if requirement is None:
            raise ValueError("未找到需求")
        checkpoint = _latest_test_point_checkpoint(session, task_id)
        points = [
            point for point in current_points(session, task_id)
            if point.is_selected and not point.is_excluded
        ] if checkpoint is not None and checkpoint.status == "confirmed" else []
        point_keys = {point.stable_key.upper() for point in points} if checkpoint is not None else None
        retrieval = session.exec(
            select(TaskRetrievalCheckpoint).where(
                TaskRetrievalCheckpoint.task_id == task_id, TaskRetrievalCheckpoint.status == "confirmed",
            ).order_by(col(TaskRetrievalCheckpoint.attempt).desc())
        ).first()
        supplemental = retrieval.supplemental_text if retrieval else ""
        evidence, labels = _all_task_citations_text(session, task_id)
        system, _ = _resolve_generate_prompt(session, task)
        model = _resolve_model(session, task)
        granularity = task.generation_granularity or "standard"
        base = base_draft.content_md
        sections = split_case_draft(base)
        spans = _case_spans(base, sections)
        original_keys = {section["case_key"].casefold(): section["case_key"] for section in sections}
        targeted: dict[str, list[str]] = defaultdict(list)
        global_issues: list[str] = []
        for issue in issues:
            keys = dict.fromkeys(
                match.group().casefold() for match in _CASE_REFERENCE.finditer(issue)
                if match.group().casefold() in spans
            )
            if not keys:
                global_issues.append(issue)
            for key in keys:
                targeted[key].append(issue)

        if targeted:
            target_blocks = [
                f"### {original_keys[key]} 的评审意见\n"
                + "\n".join(f"- {issue}" for issue in targeted[key])
                + "\n\n"
                + base[start:end]
                for key, (start, end) in spans.items() if key in targeted
            ]
            messages = [
                {"role": "system", "content": (
                    f"{system.rstrip()}\n\n# 按评审修订场景\n"
                    "仅输出被点名的场景的完整 Markdown，保留原编号及顺序。"
                    "优先级限 P0/P1/P2，使用已有的测试点与证据编号。"
                    "严禁编造实例数据、占位符或输出其他场景。"
                )},
                {"role": "user", "content": (
                    _revision_context(requirement, granularity, points, evidence)
                    + "\n\n# 待修订场景与意见\n" + "\n\n".join(target_blocks)
                    + (f"\n\n# 修订说明\n{extra_instruction.strip()}" if extra_instruction.strip() else "")
                )},
            ]
            _append_supplemental_context(messages, supplemental)
            skipped = {original_keys[key]: "missing_or_unchanged" for key in targeted}
            try:
                raw = invoke_chat(chat_fn, model=model, messages=messages, stage="revise", stream=False)
                replacements = _case_output_sections(_strip_case_output(raw))
            except CaseDraftParseError as exc:
                replacements = []
                detail["target_parse_error"] = str(exc)[:500]
            for section in replacements:
                key = section["case_key"].casefold()
                if key not in targeted:
                    continue
                original_key = original_keys[key]
                reason = _case_rejection_reason(section, point_keys, labels)
                if reason:
                    skipped[original_key] = reason
                    continue
                text = section["content_md"]
                start_key, end_key = CASE_HEADING_RE.match(text).span(1)
                text = text[:start_key] + original_key + text[end_key:]
                start, end = spans[key]
                if text.replace("\r\n", "\n") != base[start:end].replace("\r\n", "\n"):
                    modified[key] = text
                    skipped.pop(original_key)

        content = base
        for key, (start, end) in reversed(list(spans.items())):
            if key in modified:
                content = content[:start] + modified[key] + content[end:]

        if missing or global_issues or (extra_instruction.strip() and not targeted):
            notes = (
                "# 缺失场景\n" + "\n".join(f"- {item}" for item in missing)
                + "\n# 整体评审问题\n" + "\n".join(f"- {item}" for item in global_issues)
                + f"\n# 修订说明\n{extra_instruction.strip()}"
            )
            max_cases = max(config.GENERATION_GAP_FILL_MAX_CASES, min(8, len(missing)))
            messages = _build_gap_fill_messages(
                system, requirement, granularity, points, evidence,
                _summarize_generated_chunk(content, include_links=True), supplemental,
                max_cases=max_cases, revision_notes=notes,
            )
            raw = invoke_chat(chat_fn, model=model, messages=messages, stage="revise", stream=False)
            try:
                addition, diagnostics = _filter_and_normalize_gap_fill_chunk(
                    raw, point_keys=point_keys, citation_labels=labels,
                    seen_case_keys=set(original_keys.values()), max_cases=max_cases, prefix="TC-REV",
                )
            except CaseDraftParseError as exc:
                addition, diagnostics = "", {"parse_error": str(exc)[:500]}
            detail["completion"] = diagnostics
            added_keys = diagnostics.get("gap_fill_case_keys", [])
            if addition:
                # Adding a heading to a legacy one-case draft makes its implicit key
                # explicit so that its original body remains a distinct case.
                if not CASE_HEADING_RE.search(content):
                    content = f"## {sections[0]['case_key']}\n{content}"
                content += "\n\n" + addition

        if not modified and not added_keys:
            raise ValueError("未能生成符合规范的修订内容，原草稿已保留")

        with task_locks.hold(task_id):
            session.refresh(task)
            if task.status != "revising" or task.updated_at != started_at:
                return task
            version = _next_draft_version(session, task_id)
            draft = CaseDraft(
                task_id=task_id, version=version, content_md=content,
                prompt_version_ref=f"revise:review#{review.id}:from_v{base_draft.version}",
            )
            session.add(draft)
            session.flush()
            _link_draft_to_test_points(session, draft, points)
            _set_status(task, "generated")
            task.error_message = None
            session.add(task)
            preserved_count = len(sections) - len(modified)
            append_event(
                session, task_id, "revise",
                f"定向修订完成，生成 draft v{version}（修改 {len(modified)} 条，新增 {len(added_keys)} 条，"
                f"保留未改动 {preserved_count} 条）",
                detail={
                    **detail, "draft_version": version, "modified_keys": [original_keys[key] for key in modified],
                    "added_keys": added_keys, "preserved_count": preserved_count, "skipped_targets": skipped,
                },
            )
            session.commit()
            session.refresh(task)
            return task
    except Exception as exc:
        session.rollback()
        with task_locks.hold(task_id):
            session.refresh(task)
            if task.status != "revising" or task.updated_at != started_at:
                return task
            message = str(exc)[:500]
            append_event(
                session, task_id, "revise", "定向修订失败，已保留原草稿",
                detail={**detail, "error": message, "skipped_targets": skipped},
            )
            return _fail_task(session, task, message)
