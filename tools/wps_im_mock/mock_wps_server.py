"""Local Mock WPS Open Platform IM Server for E2E verification (port 9099).

Implements the 4 endpoints used by CaseGen's WpsImProvider:
- POST /oauth2/token
- POST /v7/chats/create
- POST /v7/chats/{chat_id}/members
- POST /v7/messages/create

Plus live inspection endpoints:
- GET  /                   (HTML dashboard of groups & messages)
- GET  /debug/state        (JSON snapshot)
- POST /debug/reset        (clear state)
- POST /debug/simulate-error  ({"fail": true/false, "status_code": 503})
"""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse

app = FastAPI(title="Mock WPS IM OpenAPI Server", version="0.1.0")

STATE: dict[str, Any] = {
    "tokens_issued": 0,
    "valid_tokens": set(),
    "chats": {},  # chat_id -> dict
    "messages": [],  # list of dict
    "events": [],  # chronological audit log
    "simulate_error": False,
    "simulate_status": 503,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_error_injection() -> None:
    if STATE["simulate_error"]:
        raise HTTPException(
            status_code=int(STATE["simulate_status"] or 503),
            detail="Mock WPS simulated upstream outage",
        )


def _require_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer access_token")
    token = authorization[7:].strip()
    if token not in STATE["valid_tokens"]:
        raise HTTPException(status_code=401, detail="Invalid or expired access_token")
    return token


@app.post("/oauth2/token")
def issue_token(payload: dict[str, Any]) -> dict[str, Any]:
    _check_error_injection()
    app_id = str(payload.get("app_id") or "").strip()
    app_secret = str(payload.get("app_secret") or "").strip()
    if not app_id or not app_secret:
        raise HTTPException(status_code=400, detail="app_id and app_secret are required")
    STATE["tokens_issued"] += 1
    tok = f"mock_wps_tok_{STATE['tokens_issued']}"
    STATE["valid_tokens"].add(tok)
    STATE["events"].append(
        {"ts": _now_iso(), "type": "token_issued", "app_id": app_id, "token": tok}
    )
    return {"access_token": tok, "expires_in": 3600}


@app.post("/v7/chats/create")
def create_chat(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    _check_error_injection()
    _require_bearer(authorization)
    name = str(payload.get("name") or "未命名群聊").strip()
    desc = str(payload.get("description") or "").strip()
    raw_members = payload.get("user_ids") or payload.get("member_ids") or []
    members = [str(m).strip() for m in raw_members if str(m).strip()]
    chat_id = f"wps_mock_chat_{len(STATE['chats']) + 1}"
    chat_obj = {
        "chat_id": chat_id,
        "name": name,
        "description": desc,
        "members": list(dict.fromkeys(members)),
        "created_at": _now_iso(),
    }
    STATE["chats"][chat_id] = chat_obj
    STATE["events"].append({"ts": _now_iso(), "type": "chat_created", "chat": chat_obj})
    return {"code": 0, "data": {"chat_id": chat_id, "name": name}}


@app.post("/v7/chats/{chat_id}/members")
def invite_members(
    chat_id: str,
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    _check_error_injection()
    _require_bearer(authorization)
    chat = STATE["chats"].get(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail=f"Chat {chat_id} not found")
    raw_new = payload.get("user_ids") or payload.get("member_ids") or []
    new_members = [str(m).strip() for m in raw_new if str(m).strip()]
    for m in new_members:
        if m not in chat["members"]:
            chat["members"].append(m)
    STATE["events"].append(
        {"ts": _now_iso(), "type": "members_invited", "chat_id": chat_id, "member_ids": new_members}
    )
    return {"code": 0, "data": {"chat_id": chat_id, "member_ids": new_members}}


@app.post("/v7/messages/create")
def send_message(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    _check_error_injection()
    _require_bearer(authorization)
    chat_id = str(payload.get("chat_id") or "").strip()
    if chat_id not in STATE["chats"]:
        raise HTTPException(status_code=404, detail=f"Chat {chat_id} not found")
    content = payload.get("content") if isinstance(payload.get("content"), dict) else {}
    msg_id = f"wps_mock_msg_{len(STATE['messages']) + 1}"
    msg_obj = {
        "message_id": msg_id,
        "chat_id": chat_id,
        "chat_name": STATE["chats"][chat_id]["name"],
        "msg_type": str(payload.get("msg_type") or "markdown"),
        "title": str(content.get("title") or ""),
        "text": str(content.get("text") or ""),
        "created_at": _now_iso(),
    }
    STATE["messages"].append(msg_obj)
    STATE["events"].append({"ts": _now_iso(), "type": "message_sent", "message": msg_obj})
    return {"code": 0, "data": {"message_id": msg_id}}


@app.get("/debug/state")
def debug_state() -> dict[str, Any]:
    return {
        "tokens_issued": STATE["tokens_issued"],
        "simulate_error": STATE["simulate_error"],
        "chats": list(STATE["chats"].values()),
        "messages": STATE["messages"],
        "events": STATE["events"],
    }


@app.post("/debug/reset")
def debug_reset() -> dict[str, Any]:
    STATE["tokens_issued"] = 0
    STATE["valid_tokens"].clear()
    STATE["chats"].clear()
    STATE["messages"].clear()
    STATE["events"].clear()
    STATE["simulate_error"] = False
    return {"ok": True}


@app.post("/debug/simulate-error")
def debug_simulate_error(payload: dict[str, Any]) -> dict[str, Any]:
    STATE["simulate_error"] = bool(payload.get("fail"))
    if payload.get("status_code"):
        STATE["simulate_status"] = int(payload["status_code"])
    return {"ok": True, "simulate_error": STATE["simulate_error"]}


@app.get("/", response_class=HTMLResponse)
def dashboard() -> str:
    chats_html = "".join(
        f"<div style='border:1px solid #ddd;border-radius:8px;padding:12px;margin-bottom:10px'>"
        f"<strong>{html.escape(c['name'])}</strong> <code>{html.escape(c['chat_id'])}</code><br>"
        f"<small>成员 ({len(c['members'])}): {html.escape(', '.join(c['members']) or '无')}</small>"
        f"</div>"
        for c in STATE["chats"].values()
    ) or "<p style='color:#888'>暂无已创建的群聊</p>"

    msgs_html = "".join(
        f"<div style='border:1px solid #e5e7eb;border-radius:8px;padding:12px;margin-bottom:10px;background:#fafafa'>"
        f"<div style='font-size:12px;color:#666'>{html.escape(m['created_at'])} · "
        f"<strong>{html.escape(m['chat_name'])}</strong> (<code>{html.escape(m['message_id'])}</code>)</div>"
        f"<pre style='white-space:pre-wrap;margin:8px 0 0;font-family:inherit'>{html.escape(m['text'])}</pre>"
        f"</div>"
        for m in reversed(STATE["messages"])
    ) or "<p style='color:#888'>暂无收到的机器人消息</p>"

    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Mock WPS IM 控制台</title>
<meta http-equiv="refresh" content="5">
</head><body style="font-family:system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px">
<h2>Mock WPS IM OpenAPI 服务 (127.0.0.1:9099)</h2>
<p>已签发 Token：<b>{STATE['tokens_issued']}</b> · 群聊数：<b>{len(STATE['chats'])}</b> · 消息数：<b>{len(STATE['messages'])}</b> ·
<a href="/debug/state">JSON 状态</a>（每 5 秒自动刷新）</p>
<h3>已创建群聊</h3>{chats_html}
<h3>机器人消息时间线（最新在前）</h3>{msgs_html}
</body></html>"""
