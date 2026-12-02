"""Retrieval strategy protocol, default external-knowledge adapter, and checkpoint stage."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol, runtime_checkable

from sqlmodel import Session, func, select

from app import config
from app.models.entities import (
    GenerationTask,
    Project,
    Requirement,
    TaskCitation,
    TaskRetrievalCheckpoint,
    WikiSpace,
)
from app.models.external_wiki import ProjectKnowledgeSource
from app.services.knowledge_providers import (
    KnowledgeHit,
    ProjectKnowledgeSearchResult,
    SourceRetrievalStatus,
    SourceWarning,
    is_source_configured,
    search_knowledge_sources,
    search_project_knowledge,
)
from app.services.pipeline.common import _get_facade, _set_status
from app.services.pipeline.context import _build_query, assemble_task_context
from app.services.retrieval_agent import (
    AllowedWikiSource,
    RetrievalExecutionError,
    attach_checkpoint_to_run,
    resolve_allowed_sources,
    run_agent_retrieval,
)
from app.services.task_events import append_event
from app.services.task_stream import task_stream


@runtime_checkable
class RetrievalStrategy(Protocol):
    """Pluggable knowledge retrieval contract.

    Default execution delegates to configured external knowledge providers;
    future Agent multi-round autonomous retrieval can plug in by implementing
    this protocol and registering via ``set_retrieval_strategy`` or passing
    ``retrieval_strategy=...`` to ``run_generate``.
    """

    def retrieve(
        self,
        session: Session,
        *,
        project_id: int | None,
        query: str,
        top_k: int | None = None,
    ) -> ProjectKnowledgeSearchResult:
        ...


class ExternalKnowledgeRetrievalStrategy:
    """Default retrieval strategy delegating to project external knowledge providers."""

    def retrieve(
        self,
        session: Session,
        *,
        project_id: int | None,
        query: str,
        top_k: int | None = None,
    ) -> ProjectKnowledgeSearchResult:
        if project_id is None:
            return ProjectKnowledgeSearchResult(
                configured=False,
                empty_reason="not_configured",
                message="该项目未配置知识库，可联系管理员添加",
                hits=[],
                warnings=[],
            )
        # Honor monkeypatches applied on the task_pipeline facade for test compatibility.
        facade = _get_facade()
        search_fn = (
            getattr(facade, "search_project_knowledge", None)
            if facade is not None
            else None
        )
        if not callable(search_fn):
            search_fn = search_project_knowledge
        if top_k is None:
            return search_fn(session, int(project_id), query)
        return search_fn(session, int(project_id), query, top_k=top_k)


class DshAgentRetrievalStrategy:
    """Autonomous multi-round retrieval strategy backed by DSH + wikiprj MCP."""

    def retrieve(
        self,
        session: Session,
        *,
        project_id: int | None,
        query: str,
        top_k: int | None = None,
    ) -> ProjectKnowledgeSearchResult:
        # Fallback protocol entry when invoked without a GenerationTask context.
        return ExternalKnowledgeRetrievalStrategy().retrieve(
            session, project_id=project_id, query=query, top_k=top_k
        )

    def retrieve_for_task(
        self,
        session: Session,
        *,
        task: GenerationTask,
        requirement: Requirement,
        query: str,
    ) -> tuple[ProjectKnowledgeSearchResult, str | None]:
        return run_agent_retrieval(session, task, requirement, query=query)


_DEFAULT_RETRIEVAL_STRATEGY: RetrievalStrategy = ExternalKnowledgeRetrievalStrategy()
_current_retrieval_strategy: RetrievalStrategy = _DEFAULT_RETRIEVAL_STRATEGY


def get_retrieval_strategy() -> RetrievalStrategy:
    """Return the active process-wide retrieval strategy."""
    return _current_retrieval_strategy


def set_retrieval_strategy(strategy: RetrievalStrategy | None) -> None:
    """Override the process-wide retrieval strategy (pass None to restore default)."""
    global _current_retrieval_strategy
    _current_retrieval_strategy = (
        _DEFAULT_RETRIEVAL_STRATEGY if strategy is None else strategy
    )


def _clear_citations(session: Session, task_id: int) -> None:
    rows = session.exec(select(TaskCitation).where(TaskCitation.task_id == task_id)).all()
    for row in rows:
        session.delete(row)
    session.flush()


def load_confirmed_retrieval_context(
    checkpoint: TaskRetrievalCheckpoint,
) -> tuple[str, dict[str, Any], str, list[int]]:
    """Rebuild selected context from a confirmed retrieval checkpoint.

    Returns ``(query, assembled_context, supplemental_text, selected_citation_ids)``.
    """
    payload = json.loads(checkpoint.retrieval_json or "{}")
    if not isinstance(payload, dict) or not isinstance(payload.get("context"), dict):
        raise ValueError("Invalid retrieval checkpoint payload")
    all_context = payload.get("context") or {}
    raw_selected = json.loads(checkpoint.selected_citation_ids_json or "[]")
    selected_ids = {str(item) for item in raw_selected}
    selected_citations = {
        str(item.get("task_citation_id"))
        for item in (all_context.get("citations") or [])
        if str(item.get("task_citation_id")) in selected_ids
    }
    if selected_ids - selected_citations:
        raise ValueError("Selected citation is missing from retrieval checkpoint")

    wiki_hits = [
        item
        for item in all_context.get("wiki_hits", [])
        if str(item.get("task_citation_id")) in selected_citations
    ]
    source_hits = [
        item
        for item in all_context.get("source_hits", [])
        if str(item.get("task_citation_id")) in selected_citations
    ]
    external_hits = [
        item
        for item in all_context.get("external_hits", [])
        if str(item.get("task_citation_id")) in selected_citations
    ]
    context = assemble_task_context(
        wiki_hits,
        source_hits,
        external_hits=external_hits,
        query=checkpoint.query,
        include_explain=True,
    )
    selected_int_ids: list[int] = []
    for item in raw_selected:
        try:
            selected_int_ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return (
        checkpoint.query,
        context,
        checkpoint.supplemental_text or "",
        list(dict.fromkeys(selected_int_ids)),
    )


def _build_external_metadata(hit: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "page_no": hit.page_no,
        "chunk_id": hit.chunk_id,
        "source_name": hit.source_name,
        "provider_type": hit.provider_type,
    }
    raw = hit.raw if isinstance(hit.raw, dict) else {}
    raw_url = str(raw.get("url") or "").strip()
    if raw_url.startswith(("http://", "https://")):
        meta["source_url"] = raw_url
    raw_file_type = raw.get("file_type")
    if isinstance(raw_file_type, str) and raw_file_type.strip():
        meta["file_type"] = raw_file_type.strip()
    raw_file_pages = raw.get("file_pages")
    if isinstance(raw_file_pages, list) and raw_file_pages:
        meta["file_pages"] = raw_file_pages
    for key in (
        "external_project_id",
        "knowledge_id",
        "evidence_mode",
        "relevance",
        "reason",
        "section_id",
        "section_complete",
        "retrieval_mode",
    ):
        if raw.get(key) not in (None, ""):
            meta[key] = raw[key]
    return meta


def _detach_knowledge_source(source: ProjectKnowledgeSource) -> ProjectKnowledgeSource:
    """Create a session-independent copy for safe read-only use in worker threads."""
    return ProjectKnowledgeSource(
        id=source.id,
        project_id=source.project_id,
        name=source.name,
        provider_type=source.provider_type,
        base_url=source.base_url,
        auth_type=source.auth_type,
        credentials_json=source.credentials_json,
        config_json=source.config_json,
        priority=source.priority,
        weight=source.weight,
        enabled=source.enabled,
    )


def _hit_retrieval_mode(hit: KnowledgeHit) -> str:
    if isinstance(hit.raw, dict):
        mode = str(hit.raw.get("retrieval_mode") or "").strip()
        if mode in {"agent_mcp", "provider_api"}:
            return mode
    return "provider_api"


def _merge_search_results(
    results: list[ProjectKnowledgeSearchResult],
    *,
    source_order: list[int] | None = None,
) -> ProjectKnowledgeSearchResult:
    """Merge hits, warnings, and per-source statuses from multiple retrieval paths."""
    combined_hits: list[KnowledgeHit] = []
    combined_warnings: list[SourceWarning] = []
    status_by_key: dict[tuple[int | None, str], SourceRetrievalStatus] = {}
    status_order: list[tuple[int | None, str]] = []
    merged_agent_meta: dict[str, Any] = {}

    for res in results:
        combined_hits.extend(res.hits)
        combined_warnings.extend(res.warnings)
        if res.agent_metadata:
            merged_agent_meta.update(res.agent_metadata)
        for st in res.source_statuses:
            key = (st.source_id, st.source_name)
            if key not in status_by_key:
                status_order.append(key)
            status_by_key[key] = st.model_copy(deep=True)

    combined_hits.sort(
        key=lambda item: (
            float(item.weighted_score or 0.0),
            float(item.score or 0.0),
            1 if _hit_retrieval_mode(item) == "agent_mcp" else 0,
        ),
        reverse=True,
    )

    deduped_hits: list[KnowledgeHit] = []
    seen_chunk_keys: set[tuple[int | None, str]] = set()
    seen_fallback_keys: set[tuple[int | None, str, str, str]] = set()
    for hit in combined_hits:
        chunk_str = str(hit.chunk_id).strip() if hit.chunk_id is not None else ""
        has_real_chunk = chunk_str not in {"", "0"}
        chunk_key = (hit.source_id, chunk_str)
        fallback_key = (
            hit.source_id,
            (hit.file_path or hit.document_path or "").strip(),
            (hit.title or "").strip(),
            (hit.snippet or hit.evidence_snippet or "").strip()[:80],
        )
        if has_real_chunk and chunk_key in seen_chunk_keys:
            continue
        if fallback_key in seen_fallback_keys:
            continue
        if has_real_chunk:
            seen_chunk_keys.add(chunk_key)
        seen_fallback_keys.add(fallback_key)
        deduped_hits.append(hit)

    hit_counts: dict[int | None, int] = {}
    for hit in deduped_hits:
        hit_counts[hit.source_id] = hit_counts.get(hit.source_id, 0) + 1

    ordered_statuses = [status_by_key[k] for k in status_order]
    if source_order:
        rank_map = {sid: idx for idx, sid in enumerate(source_order)}
        ordered_statuses.sort(
            key=lambda item: (
                rank_map.get(item.source_id, len(rank_map)) if item.source_id is not None else len(rank_map) + 1,
                item.source_id or 0,
            )
        )
    for st in ordered_statuses:
        if st.status != "failed":
            st.hit_count = hit_counts.get(st.source_id, 0)
            if st.status == "succeeded" and st.hit_count == 0:
                st.status = "no_hits"

    configured = any(r.configured for r in results) or bool(ordered_statuses)
    if deduped_hits:
        return ProjectKnowledgeSearchResult(
            configured=True,
            empty_reason="none",
            message="",
            hits=deduped_hits,
            warnings=combined_warnings,
            source_statuses=ordered_statuses,
            agent_metadata=merged_agent_meta,
        )
    if not configured:
        return ProjectKnowledgeSearchResult(
            configured=False,
            empty_reason="not_configured",
            message="该项目未配置知识库，可联系管理员添加",
            hits=[],
            warnings=combined_warnings,
            source_statuses=ordered_statuses,
            agent_metadata=merged_agent_meta,
        )
    all_failed = (
        bool(ordered_statuses) and all(st.status == "failed" for st in ordered_statuses)
    ) or (
        not ordered_statuses and bool(results) and all(r.empty_reason == "all_sources_failed" for r in results)
    )
    if all_failed:
        summary = "; ".join(
            f"{w.source_name}: {w.message}" if w.source_name else w.message
            for w in combined_warnings
            if w.message
        ) or "外部知识库检索失败"
        return ProjectKnowledgeSearchResult(
            configured=True,
            empty_reason="all_sources_failed",
            message=summary,
            hits=[],
            warnings=combined_warnings,
            source_statuses=ordered_statuses,
            agent_metadata=merged_agent_meta,
        )
    return ProjectKnowledgeSearchResult(
        configured=True,
        empty_reason="no_hits",
        message="未检索到相关内容",
        hits=[],
        warnings=combined_warnings,
        source_statuses=ordered_statuses,
        agent_metadata=merged_agent_meta,
    )


def _agent_failed_result(
    allowed_sources: list[AllowedWikiSource],
    *,
    category: str,
    message: str,
) -> ProjectKnowledgeSearchResult:
    statuses = [
        SourceRetrievalStatus(
            source_id=src.source_id,
            source_name=src.source_name,
            provider_type=src.provider_type,
            mode="agent_mcp",
            status="failed",
            hit_count=0,
            warning_category=category,
            message=message,
        )
        for src in allowed_sources
    ]
    warnings = [
        SourceWarning(
            source_id=src.source_id,
            source_name=src.source_name,
            category=category,
            message=message,
        )
        for src in allowed_sources
    ]
    return ProjectKnowledgeSearchResult(
        configured=bool(allowed_sources),
        empty_reason="all_sources_failed",
        message=message,
        hits=[],
        warnings=warnings,
        source_statuses=statuses,
    )


def run_retrieval_stage(
    session: Session,
    task: GenerationTask,
    requirement: Requirement,
    *,
    stream_task_id: int,
    auto_review: bool = False,
    retrieval_strategy: RetrievalStrategy | None = None,
) -> GenerationTask:
    """Execute knowledge retrieval, persist TaskCitations and a pending checkpoint."""
    task_stream.status(stream_task_id, status="retrieving", message="正在检索外部知识库")
    query = _build_query(requirement)

    if task.wiki_space_id is None and task.project_id is not None:
        project_row = session.get(Project, task.project_id)
        fallback_space_id = project_row.default_wiki_space_id if project_row else None
        if fallback_space_id is None:
            first_space = session.exec(
                select(WikiSpace)
                .where(
                    WikiSpace.project_id == task.project_id,
                    WikiSpace.scope == "project",
                    WikiSpace.status == "active",
                )
                .order_by(WikiSpace.id.asc())
            ).first()
            fallback_space_id = first_space.id if first_space else None
        if fallback_space_id is not None:
            task.wiki_space_id = int(fallback_space_id)
            session.add(task)
            session.commit()

    strategy = retrieval_strategy or get_retrieval_strategy()
    use_dsh_agent = (
        isinstance(strategy, DshAgentRetrievalStrategy)
        or (
            retrieval_strategy is None
            and _current_retrieval_strategy is _DEFAULT_RETRIEVAL_STRATEGY
            and (getattr(config, "RETRIEVAL_EXECUTOR", "standard") or "standard").strip().lower() == "dsh"
        )
    )
    retrieval_run_id: str | None = None
    extra_warnings: list[SourceWarning] = []

    if use_dsh_agent:
        dsh_strategy = (
            strategy if isinstance(strategy, DshAgentRetrievalStrategy) else DshAgentRetrievalStrategy()
        )
        allowed_sources: list[AllowedWikiSource] = []
        api_sources: list[ProjectKnowledgeSource] = []
        source_order: list[int] = []
        precheck_error: RetrievalExecutionError | None = None
        try:
            allowed_sources, other_sources = resolve_allowed_sources(session, task.project_id)
            api_sources = [src for src in other_sources if is_source_configured(src)]
            if task.project_id is not None:
                ordered_rows = session.exec(
                    select(ProjectKnowledgeSource.id)
                    .where(
                        ProjectKnowledgeSource.project_id == int(task.project_id),
                        ProjectKnowledgeSource.enabled == True,  # noqa: E712
                    )
                    .order_by(ProjectKnowledgeSource.priority.asc(), ProjectKnowledgeSource.id.asc())
                ).all()
                source_order = [int(sid) for sid in ordered_rows if sid is not None]
        except RetrievalExecutionError as exc:
            precheck_error = exc

        is_hybrid = bool(allowed_sources and api_sources and precheck_error is None)
        task_stream.status(
            stream_task_id,
            status="retrieving",
            message=(
                "正在并行通过 Agent 与接口检索外部知识库"
                if is_hybrid
                else "正在通过知识检索 Agent 多轮检索外部知识库"
            ),
        )
        api_pool: ThreadPoolExecutor | None = None
        api_future = None
        if is_hybrid:
            api_snapshots = [_detach_knowledge_source(src) for src in api_sources]
            api_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hybrid-api-ret")
            api_future = api_pool.submit(
                search_knowledge_sources,
                api_snapshots,
                query,
                project_id=int(task.project_id) if task.project_id is not None else None,
            )

        try:
            if precheck_error is not None:
                raise precheck_error
            agent_res, retrieval_run_id = dsh_strategy.retrieve_for_task(
                session, task=task, requirement=requirement, query=query
            )
            session.expire_all()
            refreshed = session.get(GenerationTask, task.id)
            if refreshed is None or refreshed.status != "retrieving":
                if api_pool is not None:
                    api_pool.shutdown(wait=False, cancel_futures=True)
                return refreshed or task
            task = refreshed
            if is_hybrid and api_future is not None:
                api_res = api_future.result()
                search_res = _merge_search_results(
                    [agent_res, api_res],
                    source_order=source_order,
                )
                search_res.agent_metadata = {
                    **(search_res.agent_metadata or {}),
                    "hybrid": True,
                    "mcp_source_ids": [src.source_id for src in allowed_sources],
                    "api_source_ids": [int(src.id) for src in api_sources if src.id is not None],
                }
            else:
                search_res = agent_res
        except RetrievalExecutionError as exc:
            session.expire_all()
            refreshed = session.get(GenerationTask, task.id)
            if refreshed is not None:
                task = refreshed
            if exc.category == "cancelled" or task.status != "retrieving":
                if api_pool is not None:
                    api_pool.shutdown(wait=False, cancel_futures=True)
                return task
            can_fallback = bool(getattr(config, "RETRIEVAL_AGENT_FALLBACK_TO_STANDARD", False)) or (
                exc.category == "unsupported_sources"
            )
            if is_hybrid and api_future is not None:
                api_res = api_future.result()
                if can_fallback:
                    fallback_msg = (
                        f"Agent 知识检索未执行（{exc.category}），MCP 知识源已自动回退标准单轮检索"
                    )
                    append_event(
                        session,
                        task.id,
                        "retrieve",
                        fallback_msg,
                        detail={"category": exc.category, "fallback": "standard", "hybrid": True},
                    )
                    extra_warnings.append(
                        SourceWarning(
                            source_id=None,
                            source_name="知识检索 Agent",
                            category=exc.category,
                            message=fallback_msg,
                        )
                    )
                    mcp_ids = [src.source_id for src in allowed_sources]
                    mcp_rows = list(
                        session.exec(
                            select(ProjectKnowledgeSource)
                            .where(ProjectKnowledgeSource.id.in_(mcp_ids))
                            .order_by(ProjectKnowledgeSource.priority.asc(), ProjectKnowledgeSource.id.asc())
                        ).all()
                    )
                    fallback_res = search_knowledge_sources(
                        mcp_rows,
                        query,
                        project_id=int(task.project_id) if task.project_id is not None else None,
                        status_override="fallback_api",
                    )
                    search_res = _merge_search_results(
                        [fallback_res, api_res],
                        source_order=source_order,
                    )
                elif any(st.status != "failed" for st in api_res.source_statuses):
                    partial_msg = f"Agent 知识检索失败（{exc.category}），已保留接口知识源检索结果"
                    append_event(
                        session,
                        task.id,
                        "retrieve",
                        partial_msg,
                        detail={"category": exc.category, "executor": "dsh", "hybrid_partial": True},
                    )
                    failed_agent_res = _agent_failed_result(
                        allowed_sources,
                        category=exc.category,
                        message=f"Agent 知识检索失败（{exc.category}）",
                    )
                    search_res = _merge_search_results(
                        [failed_agent_res, api_res],
                        source_order=source_order,
                    )
                else:
                    error_msg = f"Agent 知识检索失败（{exc.category}），请检查配置或重试"
                    _set_status(task, "failed")
                    task.error_message = error_msg
                    session.add(task)
                    append_event(
                        session,
                        task.id,
                        "retrieve",
                        error_msg,
                        detail={"category": exc.category, "executor": "dsh", "hybrid": True},
                    )
                    session.commit()
                    session.refresh(task)
                    task_stream.fail(stream_task_id, message=error_msg)
                    return task
            elif can_fallback:
                fallback_msg = (
                    f"Agent 知识检索未执行（{exc.category}），已自动回退标准单轮检索"
                )
                append_event(
                    session,
                    task.id,
                    "retrieve",
                    fallback_msg,
                    detail={"category": exc.category, "fallback": "standard"},
                )
                extra_warnings.append(
                    SourceWarning(
                        source_id=None,
                        source_name="知识检索 Agent",
                        category=exc.category,
                        message=fallback_msg,
                    )
                )
                search_res = ExternalKnowledgeRetrievalStrategy().retrieve(
                    session,
                    project_id=int(task.project_id) if task.project_id is not None else None,
                    query=query,
                )
                if exc.category != "unsupported_sources" and allowed_sources:
                    allowed_ids = {src.source_id for src in allowed_sources}
                    for st in search_res.source_statuses:
                        if st.source_id in allowed_ids and st.status != "failed":
                            st.status = "fallback_api"
            else:
                error_msg = f"Agent 知识检索失败（{exc.category}），请检查配置或重试"
                _set_status(task, "failed")
                task.error_message = error_msg
                session.add(task)
                append_event(
                    session,
                    task.id,
                    "retrieve",
                    error_msg,
                    detail={"category": exc.category, "executor": "dsh"},
                )
                session.commit()
                session.refresh(task)
                task_stream.fail(stream_task_id, message=error_msg)
                return task
        finally:
            if api_pool is not None:
                api_pool.shutdown(wait=False)
    else:
        search_res = strategy.retrieve(
            session,
            project_id=int(task.project_id) if task.project_id is not None else None,
            query=query,
        )

    status_map = {
        "none": "ready",
        "not_configured": "not_configured",
        "no_hits": "no_hits",
        "all_sources_failed": "source_error",
    }
    knowledge_status = status_map.get(search_res.empty_reason, "no_hits")
    if knowledge_status == "not_configured":
        knowledge_message = "该项目未配置知识库，可联系管理员添加"
    elif knowledge_status == "no_hits":
        knowledge_message = "未检索到相关内容"
    elif knowledge_status == "source_error":
        knowledge_message = search_res.message or "外部知识库检索失败"
    else:
        knowledge_message = ""
    source_warnings = [w.model_dump() for w in [*extra_warnings, *search_res.warnings]]
    source_statuses = [st.model_dump() for st in (getattr(search_res, "source_statuses", None) or [])]

    raw_external_hits = [
        {
            "id": hit.chunk_id,
            "chunk_id": hit.chunk_id,
            "knowledge_source_id": hit.source_id,
            "source_name": hit.source_name,
            "provider_type": hit.provider_type,
            "title": hit.title,
            "path": hit.file_path or hit.document_path,
            "file_path": hit.file_path or hit.document_path,
            "document_path": hit.document_path,
            "heading_path": hit.heading_path,
            "page_no": hit.page_no,
            "score": hit.weighted_score or hit.score,
            "snippet": hit.snippet,
            "evidence_snippet": hit.evidence_snippet,
            "highlight_terms": hit.highlight_terms,
            "external_metadata": _build_external_metadata(hit),
        }
        for hit in search_res.hits
    ]

    context = assemble_task_context(
        [],
        [],
        external_hits=raw_external_hits,
        query=query,
        include_explain=True,
    )
    external_hits = list(context.get("external_hits") or [])
    _clear_citations(session, task.id)
    citation_rows: list[TaskCitation] = []
    for citation in context["citations"]:
        cids = list(citation.get("clause_ids") or [])
        ext_meta = citation.get("external_metadata") or {}
        row = TaskCitation(
            task_id=task.id,
            citation_type=citation.get("citation_type") or "external",
            wiki_page_id=citation.get("wiki_page_id"),
            source_chunk_id=citation.get("source_chunk_id"),
            title=citation.get("title") or "",
            path=citation.get("path") or "",
            score=float(citation.get("score") or 0.0),
            snippet=citation.get("snippet") or "",
            content_excerpt=citation.get("content_excerpt") or "",
            clause_ids_json=json.dumps(cids, ensure_ascii=False),
            anchor_clause=citation.get("anchor_clause"),
            knowledge_source_id=citation.get("knowledge_source_id"),
            file_path=citation.get("file_path") or citation.get("path") or None,
            heading_path=citation.get("heading_path") or None,
            external_metadata_json=(
                json.dumps(ext_meta, ensure_ascii=False)
                if (citation.get("citation_type") == "external" and ext_meta)
                else None
            ),
        )
        session.add(row)
        citation_rows.append(row)
    session.flush()

    for citation, row in zip(context["citations"], citation_rows):
        citation["task_citation_id"] = row.id
    for index, hit in enumerate(external_hits):
        if index < len(context["citations"]):
            hit["task_citation_id"] = context["citations"][index].get("task_citation_id")

    hit_count = len(context["citations"])
    agent_hit_count = sum(
        1
        for hit in external_hits
        if (hit.get("external_metadata") or {}).get("retrieval_mode") == "agent_mcp"
    )
    api_hit_count = sum(
        1
        for hit in external_hits
        if (hit.get("external_metadata") or {}).get("retrieval_mode") == "provider_api"
    )
    has_hybrid_modes = {st.get("mode") for st in source_statuses} >= {"agent_mcp", "provider_api"}
    retrieve_summary = (
        f"检索完成：外部知识 {len(external_hits)} 条（Agent {agent_hit_count} 条，接口 {api_hit_count} 条）"
        if has_hybrid_modes
        else f"检索完成：外部知识 {len(external_hits)} 条"
    )
    append_event(
        session,
        task.id,
        "retrieve",
        retrieve_summary,
        detail={
            "query": query,
            "hit_count": hit_count,
            "knowledge_status": knowledge_status,
            "source_warnings": source_warnings,
            "source_statuses": source_statuses,
            "context_budgets": context["budgets"],
            "context_explain": context.get("explain"),
        },
    )
    if hit_count == 0:
        append_event(
            session,
            task.id,
            "retrieve",
            knowledge_message or "未检索到外部知识，用户确认后可继续生成",
        )

    attempt = (
        session.exec(
            select(func.max(TaskRetrievalCheckpoint.attempt)).where(
                TaskRetrievalCheckpoint.task_id == task.id
            )
        ).one()
        or 0
    ) + 1
    agent_metadata = getattr(search_res, "agent_metadata", None) or {}
    snapshot: dict[str, Any] = {
        "context": context,
        "conflict_groups": [],
        "requires_knowledge_decision": False,
        "knowledge_status": knowledge_status,
        "knowledge_message": knowledge_message,
        "source_warnings": source_warnings,
        "source_statuses": source_statuses,
    }
    if agent_metadata:
        snapshot["agent_retrieval"] = agent_metadata
    snapshot_json = json.dumps(snapshot, ensure_ascii=False, default=str)
    checkpoint = TaskRetrievalCheckpoint(
        task_id=task.id,
        attempt=int(attempt),
        status="pending",
        auto_review=auto_review,
        query=query,
        retrieval_json=snapshot_json,
        candidate_citation_ids_json=json.dumps([r.id for r in citation_rows]),
        version=1,
    )
    session.add(checkpoint)
    session.flush()
    attach_checkpoint_to_run(session, retrieval_run_id, checkpoint.id)
    _set_status(task, "awaiting_confirmation")
    append_event(
        session,
        task.id,
        "retrieve",
        "检索完成，等待人工确认",
        detail={
            "knowledge_status": knowledge_status,
            "requires_knowledge_decision": False,
            "conflict_count": 0,
        },
    )
    session.commit()
    session.refresh(task)
    task_stream.status(
        stream_task_id,
        status="awaiting_confirmation",
        message="检索完成，请确认引用后继续生成",
    )
    return task
