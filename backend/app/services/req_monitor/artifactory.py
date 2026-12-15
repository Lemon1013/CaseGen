"""Artifactory Webhook signature verification, version extraction, AQL poll & download."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

import httpx


def verify_webhook_secret(
    payload_bytes: bytes,
    *,
    configured_secret: str,
    signature_header: str | None = None,
    token_header: str | None = None,
) -> bool:
    secret = (configured_secret or "").strip()
    if not secret:
        return False
    if token_header and hmac.compare_digest(token_header.strip(), secret):
        return True
    if signature_header:
        sig = signature_header.strip()
        if sig.lower().startswith("sha256="):
            sig = sig[7:]
        expected = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig.lower(), expected.lower())
    return False


def extract_version_from_path(path: str, version_regex: str) -> str | None:
    pattern = (version_regex or "").strip() or r"(V?\d+\.\d+\.\d+)"
    try:
        match = re.search(pattern, path or "", re.IGNORECASE)
    except re.error:
        return None
    if not match:
        return None
    if match.groups():
        return match.group(1).strip()
    return match.group(0).strip()


def semantic_version_key(version: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", version or "")]
    return tuple(nums) if nums else (0,)


def poll_artifactory_aql(
    *,
    artifactory_url: str,
    repo: str,
    path_pattern: str = "",
    token: str = "",
    last_cursor: str | None = None,
    timeout_sec: float = 15.0,
) -> tuple[list[dict[str, Any]], str | None]:
    base = (artifactory_url or "").strip().rstrip("/")
    if not base or not repo:
        return [], last_cursor
    criteria: dict[str, Any] = {
        "repo": repo.strip(),
        "type": "file",
    }
    if path_pattern and path_pattern.strip():
        criteria["path"] = {"$match": path_pattern.strip()}
    if last_cursor:
        criteria["created"] = {"$gt": last_cursor}
    aql = f'items.find({criteria}).sort({{"$asc": ["created"]}}).limit(50)'.replace("'", '"')
    headers = {"Content-Type": "text/plain"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with httpx.Client(timeout=timeout_sec, trust_env=False) as client:
        resp = client.post(f"{base}/api/search/aql", content=aql, headers=headers)
        resp.raise_for_status()
        results = list((resp.json() or {}).get("results") or [])
    next_cursor = str(results[-1].get("created")) if results and results[-1].get("created") else last_cursor
    return results, next_cursor


def download_artifactory_artifact(
    *,
    artifactory_url: str,
    repo: str,
    rel_path: str,
    token: str = "",
    timeout_sec: float = 60.0,
) -> bytes:
    base = (artifactory_url or "").strip().rstrip("/")
    clean_rel = rel_path.lstrip("/")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(timeout=timeout_sec, trust_env=False) as client:
        resp = client.get(f"{base}/{repo.strip('/')}/{clean_rel}", headers=headers)
        resp.raise_for_status()
        return resp.content


def test_artifactory_connection(*, artifactory_url: str, token: str = "") -> dict[str, Any]:
    base = (artifactory_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "message": "Artifactory URL 未配置"}
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            resp = client.get(f"{base}/api/system/ping", headers=headers)
            resp.raise_for_status()
            return {"ok": True, "message": f"连接成功（{resp.text.strip() or 'OK'}）"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"Artifactory 连接失败: {exc}"}
