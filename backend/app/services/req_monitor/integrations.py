"""Optional GitLab Markdown snapshot exporter and IM Webhook notifier."""

from __future__ import annotations

import base64
from typing import Any

import httpx


def export_gitlab_snapshot(
    *,
    gitlab_url: str,
    project_id_or_path: str,
    token: str,
    version: str,
    files: dict[str, str],
) -> tuple[bool, str]:
    """Commit normalized Markdown files & version tag to GitLab (best-effort)."""
    base = (gitlab_url or "").strip().rstrip("/")
    proj = (project_id_or_path or "").strip()
    if not base or not proj or not token or not files:
        return False, "GitLab 配置不完整，已跳过"
    encoded_proj = proj.replace("/", "%2F")
    headers = {"PRIVATE-TOKEN": token}
    actions = [
        {
            "action": "create",
            "file_path": path,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "encoding": "base64",
        }
        for path, content in files.items()
    ]
    payload = {
        "branch": "main",
        "commit_message": f"chore(req-monitor): snapshot {version}",
        "actions": actions,
    }
    try:
        with httpx.Client(timeout=20.0, trust_env=False) as client:
            resp = client.post(
                f"{base}/api/v4/projects/{encoded_proj}/repository/commits",
                json=payload,
                headers=headers,
            )
            resp.raise_for_status()
            client.post(
                f"{base}/api/v4/projects/{encoded_proj}/repository/tags",
                json={"tag_name": version, "ref": "main"},
                headers=headers,
            )
        return True, f"已推送 GitLab 快照与 tag {version}"
    except Exception as exc:  # noqa: BLE001
        return False, f"GitLab 快照导出失败（不阻塞主流程）: {exc}"


def send_monitor_notification(
    *,
    webhook_url: str,
    version: str,
    status: str,
    summary_counts: dict[str, Any],
    error_message: str | None = None,
) -> tuple[bool, str]:
    url = (webhook_url or "").strip()
    if not url:
        return False, "未配置通知 Webhook"
    text_msg = (
        f"[CaseGen 需求监控] 版本 {version} 状态：{status}。"
        + (f" 错误：{error_message}" if error_message else f" 概览：{summary_counts}")
    )
    payload = {
        "msgtype": "text",
        "text": {"content": text_msg},
        "version": version,
        "status": status,
        "summary": summary_counts,
    }
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
        return True, "通知发送成功"
    except Exception as exc:  # noqa: BLE001
        return False, f"通知发送失败: {exc}"
