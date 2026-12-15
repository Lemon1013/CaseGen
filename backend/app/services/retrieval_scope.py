"""Trusted per-run scope and canonical DSH MCP evidence on a shared workspace."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlmodel import Session, select

from app.models.external_wiki import ProjectKnowledgeSource
from app.services.knowledge_providers.base import parse_json_dict

SCOPE_FILE = ".casegen-retrieval-scope.json"
CHAT_SCOPE_FILE = ".casegen-chat-scope.json"
LEDGER_FILE = ".casegen-retrieval-ledger.json"
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MAX_CHAT_MCP_TOOL_CALLS = 200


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


def normalize_uuid(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return str(UUID(text))
    except (ValueError, TypeError, AttributeError):
        return ""


def load_bound_mcp_sources(
    session: Session,
    project_id: int | None,
    *,
    strict_server_name: bool = False,
) -> tuple[list[AllowedWikiSource], list[ProjectKnowledgeSource]]:
    """Return MCP-capable bound sources and remaining enabled sources.

    When ``strict_server_name`` is True, an invalid ``mcp_server_name`` raises
    ``ValueError`` (used by the retrieval pipeline).  When False (chat mode),
    invalid entries are skipped so a single bad source cannot block chat.
    """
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
        ext_pid = normalize_uuid(cfg.get("external_project_id"))
        if not ext_pid:
            others.append(row)
            continue
        server_name = str(
            cfg.get("mcp_server_name")
            or ("weknora" if row.provider_type == "weknora" else "casegen_wiki")
        ).strip()
        if not SERVER_NAME_RE.fullmatch(server_name):
            if strict_server_name:
                raise ValueError("MCP 服务名称无效")
            others.append(row)
            continue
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


def write_scope(workspace: Path, run_id: str, sources: list[Any], max_tool_calls: int) -> None:
    payload = {
        "version": 1,
        "run_id": run_id,
        "max_tool_calls": min(24, max(1, int(max_tool_calls))),
        "sources": [
            {
                "provider_type": source.provider_type,
                "external_project_id": source.external_project_id,
                "mcp_server_name": source.mcp_server_name,
            }
            for source in sources
        ],
    }
    with (workspace / SCOPE_FILE).open("x", encoding="utf-8") as handle:
        os.chmod(handle.name, 0o600)
        json.dump(payload, handle, ensure_ascii=False)


def write_chat_scope(
    workspace: Path,
    project_id: str | int,
    sources: list[Any],
    *,
    max_tool_calls: int = MAX_CHAT_MCP_TOOL_CALLS,
) -> Path:
    """Atomically write the trusted per-project MCP scope file for agent chat.

    Unlike one-shot retrieval runs, chat sessions share the project workspace
    across turns and concurrent conversations, so every write uses a sibling
    temp file plus ``os.replace``.  Writing ``sources: []`` when a project has
    no bound MCP sources immediately revokes stale bindings for active sessions.
    """
    resolved_ws = Path(workspace).resolve()
    resolved_ws.mkdir(parents=True, exist_ok=True)
    target = resolved_ws / CHAT_SCOPE_FILE
    if target.is_symlink():
        raise ValueError("invalid chat scope path")

    payload = {
        "version": 1,
        "project_id": str(project_id or "").strip(),
        "max_tool_calls": min(MAX_CHAT_MCP_TOOL_CALLS, max(1, int(max_tool_calls))),
        "sources": [
            {
                "provider_type": str(source.provider_type),
                "external_project_id": str(source.external_project_id),
                "mcp_server_name": str(source.mcp_server_name),
            }
            for source in sources
        ],
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".casegen-chat-scope-", suffix=".tmp", dir=str(resolved_ws))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def read_weknora_evidence(workspace: Path, run_id: str, sources: list[Any]) -> list[dict[str, Any]]:
    """Read the guard-owned ledger; never reconstruct provenance from model text."""
    filename = workspace / LEDGER_FILE
    if filename.is_symlink() or filename.resolve().parent != workspace.resolve():
        raise ValueError("invalid evidence ledger path")
    if not filename.exists():
        if any(source.provider_type == "weknora" for source in sources):
            raise ValueError("WeKnora scope guard acknowledgement missing")
        return []
    if filename.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("evidence ledger too large")
    payload = json.loads(filename.read_text(encoding="utf-8"))
    if payload.get("version") != 1 or payload.get("run_id") != run_id:
        raise ValueError("evidence ledger ownership mismatch")
    if payload.get("error"):
        raise ValueError("scope guard rejected evidence")
    records = payload.get("records")
    if not isinstance(records, list) or len(records) > 24:
        raise ValueError("invalid evidence records")
    allowed = {
        (source.mcp_server_name, source.external_project_id)
        for source in sources if source.provider_type == "weknora"
    }
    result: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict) or record.get("tool") not in {"search_knowledge", "read_document"}:
            raise ValueError("invalid evidence tool")
        rows = record.get("evidence")
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("invalid evidence rows")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid evidence row")
            if (record.get("server_name"), row.get("knowledge_base_id")) not in allowed:
                raise ValueError("evidence outside bound knowledge bases")
            for key in ("knowledge_base_id", "knowledge_id", "chunk_id"):
                value = row.get(key)
                if not isinstance(value, str) or str(UUID(value)) != value:
                    raise ValueError("invalid evidence id")
            if not isinstance(row.get("content"), str) or len(row["content"]) > 24000:
                raise ValueError("invalid evidence content")
            result.append({**row, "tool": record["tool"]})
    return result
