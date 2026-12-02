"""Pipeline-only DSH autonomous knowledge retrieval agent.

Delegates multi-round query decomposition, section evidence reading and noise
filtering to DSH (``casegen-retrieval`` preset + read-only ``wikiprj`` MCP),
while enforcing server-side source scoping and Tool Ledger evidence grounding.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import config
from app.models.entities import GenerationTask, Requirement, TaskRetrievalRun
from app.models.external_wiki import ProjectKnowledgeSource
from app.services import agent_gateway
from app.services.knowledge_providers.base import (
    KnowledgeHit,
    ProjectKnowledgeSearchResult,
    SourceRetrievalStatus,
    parse_json_dict,
)
from app.services.llm_http import select_environment_proxy
from app.services.pipeline.common import _focus_tags
from app.services.task_events import append_event
from app.services.task_locks import task_locks
from app.services.task_state import transition
from app.services.test_points import task_dimensions
from app.services.retrieval_scope import SERVER_NAME_RE, read_weknora_evidence, write_scope

logger = logging.getLogger(__name__)

ACTIVE = frozenset({"preparing", "running"})
SCHEMA_VERSION = "retrieval-result.v1"
_MAX_RESULT_CHARS = 128000
_MAX_SECTION_CHARS = 24000
_RELEVANCE_SCORE = {"high": 1.0, "medium": 0.75, "low": 0.5}
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)

_live_lock = threading.Lock()
_live_runs: set[str] = set()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def active_retrieval_run_ids() -> set[str]:
    with _live_lock:
        return set(_live_runs)


class RetrievalExecutionError(RuntimeError):
    def __init__(self, category: str, message: str | None = None):
        self.category = category
        super().__init__(message or f"Agent 知识检索未完成（{category}）")


@dataclass(frozen=True)
class AllowedWikiSource:
    source_id: int
    source_name: str
    provider_type: str
    external_project_id: str
    external_project_name: str
    weight: float = 1.0
    mcp_server_name: str = "casegen_wiki"
    top_k: int = 6


def _normalize_uuid(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return str(UUID(text))
    except (ValueError, TypeError, AttributeError):
        return ""


def resolve_allowed_sources(
    session: Session,
    project_id: int | None,
) -> tuple[list[AllowedWikiSource], list[ProjectKnowledgeSource]]:
    """Return MCP-capable bound sources and remaining enabled sources."""
    if project_id is None:
        return [], []
    rows = session.exec(
        select(ProjectKnowledgeSource)
        .where(
            ProjectKnowledgeSource.project_id == int(project_id),
            ProjectKnowledgeSource.enabled == True,  # noqa: E712
        )
        .order_by(
            ProjectKnowledgeSource.priority.asc(),
            ProjectKnowledgeSource.id.asc(),
        )
    ).all()
    allowed: list[AllowedWikiSource] = []
    others: list[ProjectKnowledgeSource] = []
    for row in rows:
        if row.provider_type not in {"llm_wiki_django", "weknora"}:
            others.append(row)
            continue
        cfg = parse_json_dict(row.config_json)
        ext_pid = _normalize_uuid(cfg.get("external_project_id"))
        if not ext_pid:
            others.append(row)
            continue
        server_name = str(cfg.get("mcp_server_name") or (
            "weknora" if row.provider_type == "weknora" else "casegen_wiki"
        )).strip()
        if not SERVER_NAME_RE.fullmatch(server_name):
            raise RetrievalExecutionError("source_configuration", "MCP 服务名称无效")
        try:
            raw_top_k = int(cfg.get("top_k") if cfg.get("top_k") is not None else 6)
        except (TypeError, ValueError):
            raw_top_k = 6
        source_top_k = max(1, min(raw_top_k, 50))
        allowed.append(
            AllowedWikiSource(
                source_id=int(row.id) if row.id is not None else 0,
                source_name=str(row.name or "外部知识库"),
                provider_type=str(row.provider_type),
                external_project_id=ext_pid,
                external_project_name=str(cfg.get("external_project_name") or ""),
                weight=float(row.weight if row.weight is not None else 1.0),
                mcp_server_name=server_name,
                top_k=source_top_k,
            )
        )
    return allowed, others


# ---------------------------------------------------------------------------
# Tool Ledger (server-side verifiable evidence captured from DSH SSE)
# ---------------------------------------------------------------------------


@dataclass
class _SectionAccumulator:
    project_id: str
    chunk_id: int | str
    path: str = ""
    title: str = ""
    heading_path: str = ""
    section_id: Any = None
    total_chars: int = 0
    complete: bool = False
    slices: dict[int, str] = field(default_factory=dict)

    def add_slice(
        self,
        *,
        offset: int,
        content: str,
        path: str = "",
        title: str = "",
        heading_path: str = "",
        section_id: Any = None,
        total_chars: int = 0,
        complete: bool = False,
    ) -> None:
        if path and not self.path:
            self.path = path
        if title and not self.title:
            self.title = title
        if heading_path and not self.heading_path:
            self.heading_path = heading_path
        if section_id is not None and self.section_id is None:
            self.section_id = section_id
        if total_chars > self.total_chars:
            self.total_chars = total_chars
        if complete:
            self.complete = True
        if content:
            existing = self.slices.get(offset, "")
            if len(content) >= len(existing):
                self.slices[offset] = content

    def merged_content(self) -> str:
        if not self.slices:
            return ""
        parts: list[str] = []
        cursor = 0
        for offset in sorted(self.slices.keys()):
            text = self.slices[offset]
            if not text:
                continue
            if not parts:
                parts.append(text)
                cursor = offset + len(text)
                continue
            if offset < cursor:
                overlap = cursor - offset
                if overlap < len(text):
                    parts.append(text[overlap:])
                    cursor = offset + len(text)
            elif offset == cursor:
                parts.append(text)
                cursor = offset + len(text)
            else:
                parts.append("\n...\n" + text)
                cursor = offset + len(text)
        merged = "".join(parts)
        return merged[:_MAX_SECTION_CHARS]


def _short_tool_kind(tool_name: str) -> str:
    lower = (tool_name or "").strip().lower()
    if lower == "wiki_search" or lower.endswith("__wiki_search"):
        return "wiki_search"
    if lower == "wiki_read_evidence" or lower.endswith("__wiki_read_evidence"):
        return "wiki_read_evidence"
    if lower.endswith("__search_knowledge"):
        return "weknora_search"
    if lower.endswith("__read_document"):
        return "weknora_read"
    return ""


def _parse_json_maybe(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _unwrap_tool_result_payload(raw: Any) -> dict[str, Any] | None:
    """Decode raw SSE tool_result into the underlying MCP JSON object.

    ``dsh-web-service`` may serialize a content block verbatim as
    ``{"type":"text","text":"{...}"}`` (or newline-joined JSON objects).
    """
    parsed = _parse_json_maybe(raw)
    if isinstance(parsed, dict):
        if parsed.get("type") == "text" and isinstance(parsed.get("text"), str):
            inner = _parse_json_maybe(parsed["text"])
            if isinstance(inner, dict):
                return inner
        if isinstance(parsed.get("content"), list):
            for block in parsed["content"]:
                if isinstance(block, Mapping) and isinstance(block.get("text"), str):
                    inner = _parse_json_maybe(block["text"])
                    if isinstance(inner, dict):
                        return inner
        return parsed
    if isinstance(raw, str):
        for line in raw.splitlines():
            candidate = _parse_json_maybe(line)
            if isinstance(candidate, dict):
                if candidate.get("type") == "text" and isinstance(candidate.get("text"), str):
                    inner = _parse_json_maybe(candidate["text"])
                    if isinstance(inner, dict):
                        return inner
                return candidate
    return None


class ToolLedger:
    """Authoritative record of wiki_search and wiki_read_evidence results."""

    def __init__(self) -> None:
        self._pending_by_id: dict[str, dict[str, Any]] = {}
        self._pending_fifo: list[dict[str, Any]] = []
        self.search_records: dict[tuple[str, int | str], dict[str, Any]] = {}
        self.section_records: dict[tuple[str, int | str], _SectionAccumulator] = {}
        self.tool_calls_count: int = 0
        self.search_calls_count: int = 0
        self.read_calls_count: int = 0
        self.error_results_count: int = 0
        self.queries: list[str] = []

    def record(self, event: Mapping[str, Any]) -> None:
        kind = str(event.get("kind") or "").strip().lower()
        if kind == "tool_call":
            self._record_call(event)
        elif kind == "tool_result":
            self._record_result(event)

    def _record_call(self, event: Mapping[str, Any]) -> None:
        self.tool_calls_count += 1
        call_id = str(event.get("id") or "").strip()
        raw_name = str(event.get("name") or "").strip()
        tool_kind = _short_tool_kind(raw_name)
        args = _parse_json_maybe(event.get("arguments"))
        if not isinstance(args, dict):
            args = {}
        entry = {"id": call_id, "name": raw_name, "tool_kind": tool_kind, "arguments": args}
        if call_id:
            self._pending_by_id[call_id] = entry
        self._pending_fifo.append(entry)
        if tool_kind in {"wiki_search", "weknora_search"}:
            self.search_calls_count += 1
            query = str(args.get("query") or "").strip()
            if query:
                self.queries.append(query[:200])
        elif tool_kind in {"wiki_read_evidence", "weknora_read"}:
            self.read_calls_count += 1

    def _pop_call(self, call_id: str, fallback_name: str) -> dict[str, Any]:
        if call_id and call_id in self._pending_by_id:
            entry = self._pending_by_id.pop(call_id)
            try:
                self._pending_fifo.remove(entry)
            except ValueError:
                pass
            return entry
        if fallback_name:
            target_kind = _short_tool_kind(fallback_name)
            for idx, entry in enumerate(self._pending_fifo):
                if entry["tool_kind"] == target_kind or entry["name"] == fallback_name:
                    popped = self._pending_fifo.pop(idx)
                    if popped["id"]:
                        self._pending_by_id.pop(popped["id"], None)
                    return popped
        if self._pending_fifo:
            popped = self._pending_fifo.pop(0)
            if popped["id"]:
                self._pending_by_id.pop(popped["id"], None)
            return popped
        return {"id": call_id, "name": fallback_name, "tool_kind": _short_tool_kind(fallback_name), "arguments": {}}

    def _record_result(self, event: Mapping[str, Any]) -> None:
        call_id = str(event.get("id") or "").strip()
        fallback_name = str(event.get("name") or "").strip()
        call_entry = self._pop_call(call_id, fallback_name)
        if event.get("is_error"):
            self.error_results_count += 1
            return
        payload = _unwrap_tool_result_payload(event.get("result"))
        if not isinstance(payload, dict):
            return
        tool_kind = call_entry.get("tool_kind") or ""
        if not tool_kind:
            if isinstance(payload.get("results"), list):
                tool_kind = "wiki_search"
            elif "content" in payload and "chunkId" in payload:
                tool_kind = "wiki_read_evidence"
        if tool_kind == "wiki_search":
            self._ingest_search_payload(payload, call_entry.get("arguments") or {})
        elif tool_kind == "wiki_read_evidence":
            self._ingest_section_payload(payload, call_entry.get("arguments") or {})

    def _ingest_search_payload(self, payload: Mapping[str, Any], args: Mapping[str, Any]) -> None:
        project_id = _normalize_uuid(payload.get("projectId") or args.get("projectId"))
        results = payload.get("results")
        if not project_id or not isinstance(results, list):
            return
        for row in results:
            if not isinstance(row, Mapping):
                continue
            raw_chunk = row.get("chunkId")
            try:
                chunk_id = int(raw_chunk)
            except (TypeError, ValueError):
                continue
            if chunk_id <= 0:
                continue
            key = (project_id, chunk_id)
            score = float(row.get("score") or 0.0)
            existing = self.search_records.get(key)
            if existing is not None and float(existing.get("score") or 0.0) >= score:
                continue
            self.search_records[key] = {
                "project_id": project_id,
                "chunk_id": chunk_id,
                "path": str(row.get("path") or ""),
                "title": str(row.get("title") or ""),
                "snippet": str(row.get("snippet") or ""),
                "heading_path": str(row.get("headingPath") or ""),
                "page_no": row.get("pageNo"),
                "score": score,
                "document_version_id": row.get("documentVersionId"),
            }

    def _ingest_section_payload(self, payload: Mapping[str, Any], args: Mapping[str, Any]) -> None:
        project_id = _normalize_uuid(payload.get("projectId") or args.get("projectId"))
        raw_chunk = payload.get("chunkId") if payload.get("chunkId") is not None else args.get("chunkId")
        try:
            chunk_id = int(raw_chunk)
        except (TypeError, ValueError):
            return
        if not project_id or chunk_id <= 0:
            return
        content = str(payload.get("content") or "")
        if not content:
            return
        offset = int(payload.get("offset") or 0)
        key = (project_id, chunk_id)
        acc = self.section_records.get(key)
        if acc is None:
            acc = _SectionAccumulator(project_id=project_id, chunk_id=chunk_id)
            self.section_records[key] = acc
        acc.add_slice(
            offset=offset,
            content=content,
            path=str(payload.get("path") or ""),
            title=str(payload.get("title") or ""),
            heading_path=str(payload.get("headingPath") or ""),
            section_id=payload.get("sectionId"),
            total_chars=int(payload.get("totalChars") or len(content)),
            complete=bool(payload.get("complete")),
        )

    def register_direct_section(self, payload: Mapping[str, Any]) -> None:
        self._ingest_section_payload(payload, {})

    def load_weknora_evidence(self, workspace: Path, run_id: str, sources: list[AllowedWikiSource]) -> None:
        try:
            rows = read_weknora_evidence(workspace, run_id, sources)
        except (ValueError, OSError, TypeError, AttributeError) as exc:
            raise RetrievalExecutionError("scope_verification", "检索范围守卫或可信证据账本未通过核验，请检查 DSH preset 部署") from exc
        for row in rows:
            key = (row["knowledge_base_id"], row["chunk_id"])
            entry = {
                "project_id": row["knowledge_base_id"], "chunk_id": row["chunk_id"],
                "path": "chunks/" + row["chunk_id"], "title": str(row.get("title") or ""),
                "snippet": row["content"], "score": float(row.get("score") or 0),
                "knowledge_id": row["knowledge_id"],
            }
            existing = self.search_records.get(key)
            # Search scores belong to different subqueries. Retain the best
            # observed hit, as the Django ledger does, instead of letting a
            # broad final query overwrite stronger evidence from an earlier one.
            if existing is None or (
                row["tool"] == "search_knowledge"
                and entry["score"] > float(existing.get("score") or 0)
            ):
                self.search_records[key] = entry
            if row["tool"] == "read_document":
                acc = _SectionAccumulator(project_id=key[0], chunk_id=key[1])
                acc.add_slice(offset=0, content=row["content"], path=entry["path"], title=entry["title"])
                self.section_records[key] = acc

    def lookup(self, project_id: str, chunk_id: int | str) -> tuple[dict[str, Any] | None, _SectionAccumulator | None]:
        key = (project_id, chunk_id)
        return self.search_records.get(key), self.section_records.get(key)

    def summary(self) -> dict[str, Any]:
        return {
            "tool_calls_count": self.tool_calls_count,
            "search_calls_count": self.search_calls_count,
            "read_calls_count": self.read_calls_count,
            "error_results_count": self.error_results_count,
            "unique_search_chunks": len(self.search_records),
            "unique_section_chunks": len(self.section_records),
            "queries": self.queries[:24],
        }


# ---------------------------------------------------------------------------
# Optional direct MCP verification fallback (when WIKI_MCP_URL & TOKEN are set)
# ---------------------------------------------------------------------------


def _fetch_mcp_evidence(
    project_id: str,
    chunk_id: int,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any] | None:
    url = (getattr(config, "WIKI_MCP_URL", "") or "").strip()
    token = (getattr(config, "WIKI_MCP_TOKEN", "") or "").strip()
    if not url or not token:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-03-26",
    }
    body = {
        "jsonrpc": "2.0",
        "id": f"verify-{chunk_id}",
        "method": "tools/call",
        "params": {
            "name": "wiki_read_evidence",
            "arguments": {"projectId": project_id, "chunkId": int(chunk_id), "offset": 0, "maxChars": 12000},
        },
    }
    try:
        client_transport = transport
        owned: httpx.BaseTransport | None = None
        if client_transport is None:
            owned = httpx.HTTPTransport(proxy=select_environment_proxy(url), trust_env=True)
            client_transport = owned
        with httpx.Client(timeout=httpx.Timeout(10.0), transport=client_transport, trust_env=True) as client:
            resp = client.post(url, json=body, headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json()
        result = data.get("result") if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get("isError"):
            return None
        blocks = result.get("content")
        if not isinstance(blocks, list) or not blocks:
            return None
        text = blocks[0].get("text") if isinstance(blocks[0], Mapping) else None
        parsed = _parse_json_maybe(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        logger.warning("后端 MCP 证据核验失败 chunk_id=%s", chunk_id)
        return None


# ---------------------------------------------------------------------------
# Strict JSON parser & evidence grounding
# ---------------------------------------------------------------------------


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("empty response")
    candidates = [text]
    for match in _JSON_FENCE_RE.finditer(text):
        inner = match.group(1).strip()
        if inner:
            candidates.insert(0, inner)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("invalid JSON object")


def _clean_str_list(value: Any, *, max_items: int = 30, max_len: int = 500) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(item.strip()[:max_len])
            if len(out) >= max_items:
                break
    return out


def _clean_dropped_noise(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[:30]:
        if not isinstance(item, Mapping):
            continue
        row: dict[str, Any] = {
            "title": str(item.get("title") or "").strip()[:200],
            "reason": str(item.get("reason") or "").strip()[:300],
        }
        raw_cid = item.get("chunk_id")
        if isinstance(raw_cid, int) and not isinstance(raw_cid, bool) and raw_cid > 0:
            row["chunk_id"] = raw_cid
        if row["title"] or row["reason"] or "chunk_id" in row:
            out.append(row)
    return out


def parse_and_validate_retrieval_payload(
    raw_text: str,
    *,
    allowed_source_map: Mapping[str, AllowedWikiSource],
    ledger: ToolLedger,
    max_citations: int,
    verify_via_mcp: bool = False,
    mcp_transport: httpx.BaseTransport | None = None,
) -> tuple[ProjectKnowledgeSearchResult, dict[str, Any]]:
    """Validate ``retrieval-result.v1`` JSON and ground every hit against ToolLedger."""
    try:
        payload = _extract_json_object(raw_text)
    except ValueError as exc:
        raise RetrievalExecutionError("invalid_result", f"检索结果不是合法 JSON: {exc}") from None

    if payload.get("schema_version") != SCHEMA_VERSION:
        raise RetrievalExecutionError("invalid_result", "schema_version 不匹配 retrieval-result.v1")

    status = str(payload.get("status") or "").strip().lower()
    if status not in {"ready", "no_hits"}:
        raise RetrievalExecutionError("invalid_result", f"非法检索状态: {status}")

    raw_hits = payload.get("hits")
    if not isinstance(raw_hits, list):
        raise RetrievalExecutionError("invalid_result", "hits 必须为数组")

    search_plan = _clean_str_list(payload.get("search_plan"))
    dropped_noise = _clean_dropped_noise(payload.get("dropped_noise"))
    knowledge_gaps = _clean_str_list(payload.get("knowledge_gaps"))

    verified_hits: list[KnowledgeHit] = []
    seen_keys: set[tuple[str, int | str]] = set()
    accepted_per_source: dict[str, int] = {}
    dropped_unauthorized = 0
    dropped_unverified = 0
    dropped_over_top_k = 0
    cap = max(1, int(max_citations))

    for rank, item in enumerate(raw_hits):
        if len(verified_hits) >= cap:
            break
        if not isinstance(item, Mapping):
            dropped_unverified += 1
            continue
        ext_pid = _normalize_uuid(item.get("external_project_id"))
        source = allowed_source_map.get(ext_pid)
        if source is None:
            dropped_unauthorized += 1
            continue
        raw_chunk_id = item.get("chunk_id")
        if isinstance(raw_chunk_id, bool):
            dropped_unverified += 1
            continue
        if source.provider_type == "weknora":
            chunk_id = _normalize_uuid(raw_chunk_id) if isinstance(raw_chunk_id, str) else ""
        else:
            try:
                chunk_id = int(raw_chunk_id)
            except (TypeError, ValueError):
                chunk_id = 0
        if not chunk_id or (isinstance(chunk_id, int) and chunk_id <= 0):
            dropped_unverified += 1
            continue
        dedupe_key = (ext_pid, chunk_id)
        if dedupe_key in seen_keys:
            continue

        search_rec, section_acc = ledger.lookup(ext_pid, chunk_id)
        if search_rec is None and section_acc is None and verify_via_mcp and source.provider_type == "llm_wiki_django":
            fetched = _fetch_mcp_evidence(ext_pid, chunk_id, transport=mcp_transport)
            if fetched:
                ledger.register_direct_section(fetched)
                search_rec, section_acc = ledger.lookup(ext_pid, chunk_id)
        if search_rec is None and section_acc is None:
            dropped_unverified += 1
            continue

        seen_keys.add(dedupe_key)
        source_cap = max(1, int(getattr(source, "top_k", 6) or 6))
        if accepted_per_source.get(ext_pid, 0) >= source_cap:
            dropped_over_top_k += 1
            continue
        accepted_per_source[ext_pid] = accepted_per_source.get(ext_pid, 0) + 1
        relevance = str(item.get("relevance") or "medium").strip().lower()
        if relevance not in _RELEVANCE_SCORE:
            relevance = "medium"
        reason = str(item.get("reason") or "").strip()[:500]

        section_text = section_acc.merged_content() if section_acc is not None else ""
        search_snippet = str(search_rec.get("snippet") or "") if search_rec is not None else ""
        if section_text:
            evidence_mode = "section"
            evidence_snippet = section_text
            snippet = search_snippet or section_text[:500]
        else:
            evidence_mode = "snippet"
            evidence_snippet = search_snippet
            snippet = search_snippet

        doc_path = (
            (section_acc.path if section_acc and section_acc.path else "")
            or (str(search_rec.get("path") or "") if search_rec else "")
            or str(item.get("document_path") or "").strip()
        )
        title = (
            (section_acc.title if section_acc and section_acc.title else "")
            or (str(search_rec.get("title") or "") if search_rec else "")
            or str(item.get("title") or "").strip()
            or doc_path
        )
        heading_path = (
            (section_acc.heading_path if section_acc and section_acc.heading_path else "")
            or (str(search_rec.get("heading_path") or "") if search_rec else "")
            or str(item.get("heading_path") or "").strip()
        )
        raw_page_no = search_rec.get("page_no") if search_rec else None
        try:
            page_no = int(raw_page_no) if raw_page_no is not None else None
        except (TypeError, ValueError):
            page_no = None

        base_score = float(search_rec.get("score") or 0.0) if search_rec else 0.0
        if base_score <= 0.0:
            base_score = max(0.05, _RELEVANCE_SCORE[relevance] - rank * 0.01)
        weighted_score = round(base_score * source.weight, 6)

        verified_hits.append(
            KnowledgeHit(
                source_id=source.source_id,
                source_name=source.source_name,
                provider_type=source.provider_type,
                chunk_id=chunk_id,
                title=title,
                file_path=doc_path,
                document_path=doc_path,
                heading_path=heading_path,
                page_no=page_no,
                score=base_score,
                weighted_score=weighted_score,
                snippet=snippet,
                evidence_snippet=evidence_snippet,
                highlight_terms=[],
                raw={
                    "external_project_id": ext_pid,
                    "knowledge_id": search_rec.get("knowledge_id") if search_rec else None,
                    "evidence_mode": evidence_mode,
                    "relevance": relevance,
                    "reason": reason,
                    "section_id": section_acc.section_id if section_acc else None,
                    "section_complete": bool(section_acc.complete) if section_acc else False,
                    "retrieval_mode": "agent_mcp",
                },
            )
        )

    if status == "ready" and not verified_hits:
        raise RetrievalExecutionError(
            "no_verified_hits",
            "Agent 返回 ready 但所有引用均未通过工具账本核验",
        )

    counts_by_source: dict[int, int] = {}
    for hit in verified_hits:
        if hit.source_id is not None:
            counts_by_source[int(hit.source_id)] = counts_by_source.get(int(hit.source_id), 0) + 1
    source_statuses = [
        SourceRetrievalStatus(
            source_id=src.source_id,
            source_name=src.source_name,
            provider_type=src.provider_type,
            mode="agent_mcp",
            status="succeeded" if counts_by_source.get(src.source_id, 0) > 0 else "no_hits",
            hit_count=counts_by_source.get(src.source_id, 0),
        )
        for src in allowed_source_map.values()
    ]

    audit = {
        "schema_version": SCHEMA_VERSION,
        "status": "ready" if verified_hits else "no_hits",
        "search_plan": search_plan,
        "dropped_noise": dropped_noise,
        "knowledge_gaps": knowledge_gaps,
        "verified_hit_count": len(verified_hits),
        "dropped_unauthorized_count": dropped_unauthorized,
        "dropped_unverified_count": dropped_unverified,
        "dropped_over_top_k_count": dropped_over_top_k,
        "ledger": ledger.summary(),
    }

    if not verified_hits:
        return (
            ProjectKnowledgeSearchResult(
                configured=True,
                empty_reason="no_hits",
                message="Agent 多轮检索未命中有效外部知识证据",
                hits=[],
                warnings=[],
                source_statuses=source_statuses,
                agent_metadata=audit,
            ),
            audit,
        )

    return (
        ProjectKnowledgeSearchResult(
            configured=True,
            empty_reason="none",
            message="",
            hits=verified_hits,
            warnings=[],
            source_statuses=source_statuses,
            agent_metadata=audit,
        ),
        audit,
    )


# ---------------------------------------------------------------------------
# DSH session execution, watchdog, cancellation & lifecycle recovery
# ---------------------------------------------------------------------------


def _owns(task: GenerationTask | None, run: TaskRetrievalRun) -> bool:
    return bool(task and task.created_at == run.task_created_at and task.status == "retrieving")


def _advance(engine: Engine, run_id: str, **values: Any) -> None:
    with Session(engine) as store:
        if engine.dialect.name == "sqlite":
            store.connection().exec_driver_sql("BEGIN IMMEDIATE")
        run = store.get(TaskRetrievalRun, run_id)
        if run is None or run.status not in ACTIVE:
            raise RetrievalExecutionError("cancelled")
        task = store.get(GenerationTask, run.task_id)
        if not _owns(task, run):
            raise RetrievalExecutionError("cancelled")
        for key, value in values.items():
            setattr(run, key, value)
        store.add(run)
        store.commit()


def _mark_run_failed(engine: Engine, run_id: str, category: str) -> None:
    with Session(engine) as store:
        if engine.dialect.name == "sqlite":
            store.connection().exec_driver_sql("BEGIN IMMEDIATE")
        run = store.get(TaskRetrievalRun, run_id)
        if run is None or run.status not in ACTIVE:
            return
        run.status = "cancelled" if category == "cancelled" else "failed"
        run.error_category = category
        run.finished_at = utcnow()
        store.add(run)
        store.commit()


def _is_run_stopped(engine: Engine, run_id: str) -> bool:
    with Session(engine) as store:
        run = store.get(TaskRetrievalRun, run_id)
        if run is None or run.status not in ACTIVE:
            return True
        task = store.get(GenerationTask, run.task_id)
        return not _owns(task, run)


def cancel_retrieval_sessions(session_ids: list[str]) -> None:
    """Bounded best-effort DSH cancel; never raises."""
    if not session_ids:
        return
    with agent_gateway.request_deadline(time.monotonic() + 5):
        for sid in session_ids:
            if not sid:
                continue
            try:
                agent_gateway.cancel(sid)
            except Exception:
                logger.warning("Agent 检索会话取消失败")


@dataclass
class _Control:
    engine: Engine
    run_id: str
    deadline: float
    stall: float
    last_event: float = field(default_factory=time.monotonic)
    session_id: str = ""
    category: str = ""
    done: threading.Event = field(default_factory=threading.Event)

    def check(self) -> None:
        if self.category:
            raise RetrievalExecutionError(self.category)
        if time.monotonic() >= self.deadline:
            raise RetrievalExecutionError("timeout")

    def watch(self) -> None:
        last_db_poll = 0.0
        while not self.done.wait(0.2):
            now = time.monotonic()
            if now >= self.deadline or now - self.last_event >= self.stall:
                self.category = "timeout" if now >= self.deadline else "stall_timeout"
                try:
                    _mark_run_failed(self.engine, self.run_id, self.category)
                finally:
                    if self.session_id:
                        cancel_retrieval_sessions([self.session_id])
                return
            if now - last_db_poll >= 0.8:
                last_db_poll = now
                try:
                    if _is_run_stopped(self.engine, self.run_id):
                        self.category = "cancelled"
                        if self.session_id:
                            cancel_retrieval_sessions([self.session_id])
                        return
                except Exception:
                    pass


def _select_model(requested: str) -> tuple[str, str | None]:
    catalog = agent_gateway.list_models()
    if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
        raise RetrievalExecutionError("model_configuration")
    choices = {
        f"{row.get('provider')}/{row.get('id')}"
        for row in catalog["models"]
        if isinstance(row, dict) and row.get("provider") and row.get("id")
    }
    selected = requested
    reasoning_effort = None
    if not selected:
        default = catalog.get("defaultModel") or {}
        if isinstance(default, dict) and default.get("provider") and default.get("model"):
            selected = f"{default['provider']}/{default['model']}"
            reasoning_effort = default.get("reasoningEffort")
        else:
            defaults = [
                row
                for row in catalog["models"]
                if isinstance(row, dict) and row.get("isDefault")
            ]
            if len(defaults) == 1:
                selected = f"{defaults[0].get('provider')}/{defaults[0].get('id')}"
    if selected not in choices:
        raise RetrievalExecutionError("model_configuration")
    if reasoning_effort is not None:
        row = next(
            row
            for row in catalog["models"]
            if isinstance(row, dict) and f"{row.get('provider')}/{row.get('id')}" == selected
        )
        reasoning = row.get("reasoning") or {}
        efforts = reasoning.get("efforts", []) if isinstance(reasoning, dict) else []
        if not isinstance(reasoning_effort, str) or not isinstance(efforts, list) or not any(
            isinstance(effort, dict) and effort.get("id") == reasoning_effort for effort in efforts
        ):
            raise RetrievalExecutionError("model_configuration")
    return selected, reasoning_effort


def _workspace(run_id: str) -> Path:
    root = Path(config.agent_workspace_root()).resolve()
    parent = root / "retrievals"
    parent.mkdir(parents=True, exist_ok=True)
    candidate = parent / run_id
    path = candidate.resolve()
    if parent.is_symlink() or candidate.is_symlink() or path != candidate:
        raise RetrievalExecutionError("workspace_configuration")
    path.mkdir(parents=True, exist_ok=False, mode=0o700)
    return path


def _build_retrieval_prompt(
    *,
    run_id: str,
    task: GenerationTask,
    requirement: Requirement,
    query: str,
    allowed_sources: list[AllowedWikiSource],
    max_tool_calls: int,
    max_citations: int,
) -> str:
    payload = {
        "retrieval_run_id": run_id,
        "task_id": task.id,
        "requirement": {
            "title": (requirement.title or "").strip(),
            "description": (requirement.description or "").strip(),
            "focus_tags": _focus_tags(requirement),
        },
        "generation_granularity": task.generation_granularity or "standard",
        "test_dimensions": task_dimensions(task),
        "cleaned_query": query,
        "allowed_sources": [
            {
                "source_id": src.source_id,
                "source_name": src.source_name,
                "external_project_id": src.external_project_id,
                "external_project_name": src.external_project_name,
                "provider_type": src.provider_type,
                "mcp_server_name": src.mcp_server_name,
                "top_k": src.top_k,
            }
            for src in allowed_sources
        ],
        "limits": {
            "max_tool_calls": max_tool_calls,
            "max_citations": max_citations,
        },
    }
    return "\n".join(
        [
            "执行本次 CaseGen 外部知识库多轮检索，严格遵循 preset 的四步工作流与安全边界。",
            "任务上下文：" + json.dumps(payload, ensure_ascii=False),
            "要求：1) 仅查询 allowed_sources 内的 external_project_id。WeKnora 使用对应 mcp_server_name 的 "
            "search_knowledge，每次显式传 knowledge_base_ids（只能包含绑定 ID，禁止省略、空数组、库名称或全库检索）；"
            "read_document 的 knowledge_id 必须来自本次受限搜索。Django 使用 wiki_search/wiki_read_evidence。"
            "2) 拆分多子意图，多轮搜索并补读关键条款；3) 严格剔除跨模块噪音，按相关性排序精简，"
            "每个知识源最终保留的引用数不得超过该源配置的 top_k（总计不超过 limits.max_citations）。"
            "最终 hits 的 external_project_id 填对应知识库 ID，chunk_id 填工具返回的真实片段 ID"
            "（WeKnora 为 UUID 字符串，Django 为整数），禁止用文档 ID 代替片段 ID；"
            "最终只输出符合 retrieval-result.v1 的单个合法 JSON 对象。",
        ]
    )


def run_agent_retrieval(
    session: Session,
    task: GenerationTask,
    requirement: Requirement,
    *,
    query: str,
) -> tuple[ProjectKnowledgeSearchResult, str | None]:
    """Run DSH multi-round retrieval and return ``(search_result, run_id)``."""
    allowed_sources, other_sources = resolve_allowed_sources(session, task.project_id)
    if not allowed_sources and not other_sources:
        return (
            ProjectKnowledgeSearchResult(
                configured=False,
                empty_reason="not_configured",
                message="该项目未配置知识库，可联系管理员添加",
                hits=[],
                warnings=[],
            ),
            None,
        )
    if not allowed_sources:
        raise RetrievalExecutionError(
            "unsupported_sources",
            "当前项目未配置支持 MCP 的 Django Wiki 或 WeKnora 外部知识库",
        )
    if not config.AGENT_ENABLED:
        raise RetrievalExecutionError("agent_disabled", "AGENT_ENABLED 未开启")

    engine = session.get_bind()
    session.commit()

    allowed_source_map = {src.external_project_id: src for src in allowed_sources}
    if len(allowed_source_map) != len(allowed_sources):
        raise RetrievalExecutionError("source_configuration", "重复的知识库 ID，请避免重复绑定同一知识库")
    server_providers: dict[str, str] = {}
    for source in allowed_sources:
        old = server_providers.setdefault(source.mcp_server_name, source.provider_type)
        if old != source.provider_type:
            raise RetrievalExecutionError("source_configuration", "不同类型知识源不能使用同名 MCP 服务")
    source_total_cap = sum(max(1, int(src.top_k)) for src in allowed_sources)
    effective_max_citations = min(max(1, int(config.RETRIEVAL_AGENT_MAX_CITATIONS)), source_total_cap)
    settings = {
        "requested_model": config.RETRIEVAL_AGENT_MODEL,
        "preset": config.RETRIEVAL_AGENT_PRESET,
        "timeout_sec": int(config.RETRIEVAL_AGENT_TIMEOUT_SEC),
        "max_tool_calls": min(24, int(config.RETRIEVAL_AGENT_MAX_TOOL_CALLS)),
        "max_citations": effective_max_citations,
    }

    run_id: str | None = None
    with task_locks.hold(int(task.id)), Session(engine) as store:
        fresh_task = store.get(GenerationTask, task.id)
        if fresh_task is None or fresh_task.status != "retrieving":
            raise RetrievalExecutionError("cancelled")
        run = TaskRetrievalRun(
            task_id=int(task.id),
            task_created_at=fresh_task.created_at,
            executor="dsh",
            query=query,
            allowed_sources_json=json.dumps(
                [asdict(src) for src in allowed_sources], ensure_ascii=False
            ),
            config_json=json.dumps(settings, ensure_ascii=False),
            status="preparing",
        )
        run_id = run.id
        with _live_lock:
            _live_runs.add(run_id)
        store.add(run)
        try:
            store.commit()
        except IntegrityError:
            store.rollback()
            with _live_lock:
                _live_runs.discard(run_id)
            run_id = None
            raise RetrievalExecutionError("active_run_conflict", "当前任务已有活跃检索会话") from None

    ledger = ToolLedger()
    stats = agent_gateway.DshTurnStats()
    control = _Control(
        engine=engine,
        run_id=run_id,
        deadline=time.monotonic() + float(settings["timeout_sec"]),
        stall=float(config.AGENT_STALL_TIMEOUT_SEC),
    )
    watcher = threading.Thread(
        target=control.watch,
        name="retrieval-watch-" + run_id[:8],
        daemon=True,
    )
    watcher.start()

    try:
        with agent_gateway.agent_semaphore.acquire():
            with agent_gateway.request_deadline(control.deadline):
                control.check()
                model, reasoning_effort = _select_model(settings["requested_model"])
                presets = agent_gateway.gateway.list_presets()
                available = presets.get("presets", []) if isinstance(presets, dict) else []
                if not any(
                    isinstance(row, dict) and row.get("id") == settings["preset"]
                    for row in available
                ):
                    raise RetrievalExecutionError("preset_configuration")
                resolved_settings = {
                    **settings,
                    "model": model,
                    "reasoning_effort": reasoning_effort,
                }
                workspace = _workspace(run_id)
                write_scope(workspace, run_id, allowed_sources, settings["max_tool_calls"])
                _advance(
                    engine,
                    run_id,
                    config_json=json.dumps(resolved_settings, ensure_ascii=False),
                    workspace_dir=str(workspace),
                    started_at=utcnow(),
                )
                wid = agent_gateway.gateway.create_workspace(
                    str(workspace), title="casegen-retrieval-" + run_id
                )
                _advance(engine, run_id, dsh_workspace_id=wid)
                control.last_event = time.monotonic()
                control.check()
                sid = agent_gateway.gateway.create_session(
                    workspace_id=wid,
                    title="CaseGen 知识检索",
                    model=model,
                    agent_preset=settings["preset"],
                    reasoning_effort=reasoning_effort,
                )
                control.session_id = sid
                _advance(engine, run_id, dsh_session_id=sid)
                agent_gateway.gateway.set_permission(sid, "workspace-write")
                info = agent_gateway.gateway.get_session(sid)
                if not isinstance(info, dict) or info.get("agentPreset") != settings["preset"]:
                    raise RetrievalExecutionError("preset_configuration")
                actual_model = info.get("model") or {}
                if (
                    not isinstance(actual_model, dict)
                    or f"{actual_model.get('provider')}/{actual_model.get('model')}" != model
                ):
                    raise RetrievalExecutionError("model_configuration")
                if (
                    reasoning_effort is not None
                    and actual_model.get("reasoningEffort") != reasoning_effort
                ):
                    raise RetrievalExecutionError("model_configuration")
                if Path(str(info.get("cwd") or "")).resolve() != workspace:
                    raise RetrievalExecutionError("workspace_configuration")

                _advance(engine, run_id, status="running", prompt_started=True)
                prompt = _build_retrieval_prompt(
                    run_id=run_id,
                    task=task,
                    requirement=requirement,
                    query=query,
                    allowed_sources=allowed_sources,
                    max_tool_calls=settings["max_tool_calls"],
                    max_citations=settings["max_citations"],
                )

                def _run_turn(turn_prompt: str) -> str:
                    turn_chunks: list[str] = []
                    turn_chars = 0
                    turn_completed = False
                    for event in agent_gateway.stream_prompt(
                        sid,
                        turn_prompt,
                        model=model,
                        stats=stats,
                        should_stop=lambda: bool(control.category)
                        or time.monotonic() >= control.deadline,
                        on_tool_event=ledger.record,
                    ):
                        control.check()
                        control.last_event = time.monotonic()
                        if event.kind == "delta":
                            turn_chars += len(event.text)
                            if turn_chars > _MAX_RESULT_CHARS:
                                raise RetrievalExecutionError("output_limit")
                            turn_chunks.append(event.text)
                        elif event.kind in {"tool_call", "notice"}:
                            turn_chunks.clear()
                            turn_chars = 0
                        elif event.kind == "failed":
                            raise RetrievalExecutionError(event.category or "stream_error")
                        elif event.kind == "completed":
                            turn_completed = True
                            break
                    control.check()
                    if not turn_completed:
                        raise RetrievalExecutionError("stream_incomplete")
                    return "".join(turn_chunks)

                raw_output = _run_turn(prompt)
                ledger.load_weknora_evidence(workspace, run_id, allowed_sources)
                try:
                    search_res, audit = parse_and_validate_retrieval_payload(
                        raw_output,
                        allowed_source_map=allowed_source_map,
                        ledger=ledger,
                        max_citations=settings["max_citations"],
                        verify_via_mcp=bool(config.WIKI_MCP_URL and config.WIKI_MCP_TOKEN),
                    )
                except RetrievalExecutionError as parse_exc:
                    if parse_exc.category != "invalid_result" or time.monotonic() + 15 >= control.deadline:
                        raise
                    logger.warning(
                        "Agent 检索首轮 JSON 校验失败，尝试同会话格式修复 run_id=%s",
                        run_id,
                    )
                    repair_prompt = (
                        "你上一条输出的 JSON 存在语法或结构错误，无法解析。"
                        "不要再调用任何工具，也不要输出任何解释文字或 Markdown 围栏，"
                        "请仅基于你刚才已检索到的结果，重新输出一个严格合法的 retrieval-result.v1 JSON 对象。"
                    )
                    repaired_output = _run_turn(repair_prompt)
                    ledger.load_weknora_evidence(workspace, run_id, allowed_sources)
                    search_res, audit = parse_and_validate_retrieval_payload(
                        repaired_output,
                        allowed_source_map=allowed_source_map,
                        ledger=ledger,
                        max_citations=settings["max_citations"],
                        verify_via_mcp=bool(config.WIKI_MCP_URL and config.WIKI_MCP_TOKEN),
                    )
                    audit["json_repaired"] = True
                audit["retrieval_run_id"] = run_id
                audit["executor"] = "dsh"
                audit["model"] = model
                audit["preset"] = settings["preset"]
                search_res.agent_metadata = audit

                with Session(engine) as store:
                    if engine.dialect.name == "sqlite":
                        store.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    run_row = store.get(TaskRetrievalRun, run_id)
                    fresh_task = store.get(GenerationTask, task.id)
                    if run_row is None or run_row.status not in ACTIVE or not _owns(fresh_task, run_row):
                        raise RetrievalExecutionError("cancelled")
                    run_row.status = "succeeded"
                    run_row.finished_at = utcnow()
                    run_row.ledger_json = json.dumps(ledger.summary(), ensure_ascii=False)
                    run_row.result_json = json.dumps(audit, ensure_ascii=False)
                    run_row.stats_json = json.dumps(asdict(stats))
                    store.add(run_row)
                    store.commit()
                return search_res, run_id
    except Exception as exc:
        if control.session_id:
            cancel_retrieval_sessions([control.session_id])
        category = (
            exc.category
            if isinstance(exc, (RetrievalExecutionError, agent_gateway.AgentGatewayError))
            else "unexpected_error"
        )
        _mark_run_failed(engine, run_id, category)
        logger.warning(
            "Agent 知识检索失败 run_id=%s category=%s error_type=%s",
            run_id,
            category,
            type(exc).__name__,
        )
        if isinstance(exc, RetrievalExecutionError):
            raise
        raise RetrievalExecutionError(category) from None
    finally:
        control.done.set()
        watcher.join(timeout=0.3)
        with _live_lock:
            _live_runs.discard(run_id)
        try:
            with Session(engine) as store:
                run_row = store.get(TaskRetrievalRun, run_id)
                if run_row is not None:
                    run_row.stats_json = json.dumps(asdict(stats))
                    if run_row.ledger_json == "{}":
                        run_row.ledger_json = json.dumps(ledger.summary(), ensure_ascii=False)
                    store.add(run_row)
                    store.commit()
        except Exception:
            logger.warning("Agent 知识检索统计保存失败 run_id=%s", run_id)


def attach_checkpoint_to_run(session: Session, run_id: str | None, checkpoint_id: int | None) -> None:
    if not run_id or checkpoint_id is None:
        return
    run = session.get(TaskRetrievalRun, run_id)
    if run is not None:
        run.checkpoint_id = int(checkpoint_id)
        session.add(run)


def stop_active_retrieval(session: Session, task_id: int) -> list[str]:
    """Mark any active retrieval run for ``task_id`` as cancelled and return DSH session ids."""
    runs = session.exec(
        select(TaskRetrievalRun).where(
            TaskRetrievalRun.task_id == task_id,
            TaskRetrievalRun.status.in_(ACTIVE),
        )
    ).all()
    session_ids: list[str] = []
    now = utcnow()
    for run in runs:
        run.status = "cancelled"
        run.error_category = "cancelled"
        run.finished_at = now
        session.add(run)
        if run.dsh_session_id:
            session_ids.append(run.dsh_session_id)
    return session_ids


def interrupt_pending_retrieval(session: Session, task: GenerationTask) -> tuple[bool, list[str]]:
    """Called at startup; live runs are left alone, others are interrupted without re-prompting."""
    runs = session.exec(
        select(TaskRetrievalRun).where(
            TaskRetrievalRun.task_id == task.id,
            TaskRetrievalRun.status.in_(ACTIVE),
        )
    ).all()
    if not runs:
        return False, []
    if any(run.id in active_retrieval_run_ids() for run in runs):
        return True, []
    session_ids: list[str] = []
    now = utcnow()
    for run in runs:
        run.status = "interrupted"
        run.error_category = "process_interrupted"
        run.finished_at = now
        session.add(run)
        if run.dsh_session_id:
            session_ids.append(run.dsh_session_id)
    task.status = transition(task.status, "failed")
    task.error_message = "Agent 知识检索因进程重启中断，请手动重试"
    task.updated_at = now
    session.add(task)
    append_event(session, task.id, "recovery", task.error_message)
    return True, session_ids


def cleanup_retrieval_runs(runs: list[dict[str, Any]]) -> None:
    for run in runs:
        try:
            root = Path(config.agent_workspace_root()).resolve()
            parent = root / "retrievals"
            candidate = parent / str(run["id"])
            workspace = candidate.resolve()
            if (
                not parent.is_symlink()
                and not candidate.is_symlink()
                and workspace == candidate
                and workspace.exists()
            ):
                shutil.rmtree(workspace)
        except Exception:
            logger.warning("Agent 检索工作目录清理失败")
    with agent_gateway.request_deadline(time.monotonic() + 5):
        for run in runs:
            if run.get("session_id"):
                agent_gateway.delete_session(run["session_id"])
            if run.get("workspace_id"):
                agent_gateway.delete_workspace(run["workspace_id"])
