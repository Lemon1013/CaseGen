"""Jira REST API client with batched JQL snapshot fetching and ADF->Markdown conversion."""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx


def _extract_adf_text(node: Any) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_extract_adf_text(item) for item in node)
    if not isinstance(node, dict):
        return str(node)

    ntype = node.get("type", "")
    content = node.get("content", [])
    if ntype == "text":
        return str(node.get("text", ""))
    if ntype == "hardBreak":
        return "\n"
    if ntype in {"paragraph", "blockquote"}:
        return _extract_adf_text(content).strip() + "\n\n"
    if ntype == "heading":
        level = int((node.get("attrs") or {}).get("level") or 2)
        return f"{'#' * max(1, min(6, level))} {_extract_adf_text(content).strip()}\n\n"
    if ntype == "listItem":
        return f"- {_extract_adf_text(content).strip()}\n"
    if ntype in {"bulletList", "orderedList"}:
        return _extract_adf_text(content) + "\n"
    if ntype == "codeBlock":
        return f"```\n{_extract_adf_text(content).strip()}\n```\n\n"
    return _extract_adf_text(content)


def normalize_jira_description(raw_desc: Any) -> str:
    if raw_desc is None:
        return ""
    if isinstance(raw_desc, dict):
        return _extract_adf_text(raw_desc).strip()
    return str(raw_desc).strip()


def _build_jira_headers(auth_type: str, email: str, token: str) -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if auth_type == "basic" and email and token:
        encoded = base64.b64encode(f"{email}:{token}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_jira_issues(
    *,
    jira_url: str,
    jira_keys: list[str],
    auth_type: str = "pat",
    email: str = "",
    token: str = "",
    acceptance_field: str = "",
    timeout_sec: float = 15.0,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Fetch Jira issues in batches of 50. Returns (snapshots_by_key, logs)."""
    base = (jira_url or "").strip().rstrip("/")
    if not base or not jira_keys:
        return {}, ["Jira 未配置或清单为空，跳过远端采集"]

    headers = _build_jira_headers(auth_type, email, token)
    fields = [
        "summary",
        "description",
        "issuetype",
        "status",
        "priority",
        "components",
        "fixVersions",
        "labels",
        "issuelinks",
        "parent",
    ]
    if acceptance_field and acceptance_field.strip():
        fields.append(acceptance_field.strip())

    snapshots: dict[str, dict[str, Any]] = {}
    logs: list[str] = []

    with httpx.Client(timeout=timeout_sec, trust_env=False) as client:
        for i in range(0, len(jira_keys), 50):
            batch = jira_keys[i : i + 50]
            jql = f"key in ({','.join(batch)})"
            payload = {"jql": jql, "fields": fields, "maxResults": len(batch)}
            last_err: str | None = None
            data: dict[str, Any] | None = None
            for attempt in range(3):
                try:
                    resp = client.post(
                        f"{base}/rest/api/2/search",
                        json=payload,
                        headers=headers,
                    )
                    if resp.status_code in {429, 502, 503, 504} and attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            if data is None:
                logs.append(f"Jira 批次采集失败 ({batch[0]}..): {last_err}")
                continue
            for issue in data.get("issues", []):
                key = str(issue.get("key") or "").upper()
                flds = issue.get("fields") or {}
                issuetype = str(((flds.get("issuetype") or {}).get("name")) or "Story")
                status_name = str(((flds.get("status") or {}).get("name")) or "")
                priority_name = str(((flds.get("priority") or {}).get("name")) or "")
                acceptance = (
                    normalize_jira_description(flds.get(acceptance_field.strip()))
                    if acceptance_field and acceptance_field.strip()
                    else ""
                )
                snapshots[key] = {
                    "key": key,
                    "summary": str(flds.get("summary") or ""),
                    "description": normalize_jira_description(flds.get("description")),
                    "issuetype": issuetype,
                    "status": status_name,
                    "priority": priority_name,
                    "components": [str(c.get("name", "")) for c in (flds.get("components") or []) if isinstance(c, dict)],
                    "fix_versions": [str(v.get("name", "")) for v in (flds.get("fixVersions") or []) if isinstance(v, dict)],
                    "labels": [str(lb) for lb in (flds.get("labels") or [])],
                    "acceptance_criteria": acceptance,
                    "url": f"{base}/browse/{key}",
                }
    logs.append(f"Jira 采集完成：{len(snapshots)}/{len(jira_keys)} 条")
    return snapshots, logs


def test_jira_connection(*, jira_url: str, auth_type: str = "pat", email: str = "", token: str = "") -> dict[str, Any]:
    base = (jira_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "message": "Jira URL 未配置"}
    headers = _build_jira_headers(auth_type, email, token)
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            resp = client.get(f"{base}/rest/api/2/myself", headers=headers)
            resp.raise_for_status()
            data = resp.json()
            return {
                "ok": True,
                "message": f"连接成功（当前用户：{data.get('displayName') or data.get('name') or 'OK'}）",
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"Jira 连接失败: {exc}"}
