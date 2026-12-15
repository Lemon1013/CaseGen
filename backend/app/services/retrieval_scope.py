"""Trusted per-run scope and canonical DSH MCP evidence on a shared workspace."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID

SCOPE_FILE = ".casegen-retrieval-scope.json"
LEDGER_FILE = ".casegen-retrieval-ledger.json"
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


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
