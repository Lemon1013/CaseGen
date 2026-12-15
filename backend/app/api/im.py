"""REST API for IM bot channels, project members, delivery IM status, and IM callbacks."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlmodel import Session, col, select

from app import config
from app.db import get_session
from app.models.entities import Project
from app.models.im import ImChannel, MonitorImChat, MonitorImMessage, ProjectMember
from app.models.req_monitor import MonitorConfig, MonitorDelivery
from app.schemas.im import (
    ImChannelCreate,
    ImChannelOut,
    ImChannelTestOut,
    ImChannelUpdate,
    MonitorImChatOut,
    MonitorImMessageOut,
    MonitorImNotifyIn,
    MonitorImNotifyOut,
    ProjectMemberCreate,
    ProjectMemberOut,
    ProjectMemberUpdate,
)
from app.services.im import (
    ImError,
    get_im_provider,
    list_supported_providers,
)
from app.services.im.base import parse_extra_config
from app.services.im.notifier import notify_delivery_completed, notify_delivery_received
from app.services.permissions import is_admin, require_admin
from app.services.projects import request_project_id

router = APIRouter(tags=["im"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _channel_out(row: ImChannel) -> ImChannelOut:
    provider_slug = (row.provider or "wps").strip().lower()
    return ImChannelOut(
        id=int(row.id or 0),
        name=row.name,
        provider=provider_slug,
        base_url=row.base_url,
        app_id=row.app_id,
        has_app_secret=bool(row.app_secret),
        has_callback_secret=bool(row.callback_secret),
        public_base_url=row.public_base_url,
        extra_config=parse_extra_config(row.extra_config_json),
        is_enabled=bool(row.is_enabled),
        is_default=bool(row.is_default),
        callback_endpoint=f"/api/im/callbacks/{provider_slug}",
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _member_out(row: ProjectMember) -> ProjectMemberOut:
    return ProjectMemberOut(
        id=int(row.id or 0),
        project_id=int(row.project_id),
        name=row.name,
        role=row.role,
        im_provider=row.im_provider,
        im_user_id=row.im_user_id,
        im_account=row.im_account,
        auto_invite_to_group=bool(row.auto_invite_to_group),
        platform_user_id=row.platform_user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _chat_out(session: Session, row: MonitorImChat) -> MonitorImChatOut:
    try:
        invited = json.loads(row.invited_members_json or "[]")
        if not isinstance(invited, list):
            invited = []
    except (json.JSONDecodeError, TypeError):
        invited = []

    msgs = list(
        session.exec(
            select(MonitorImMessage)
            .where(MonitorImMessage.chat_row_id == row.id)
            .order_by(col(MonitorImMessage.id).desc())
            .limit(30)
        ).all()
    )
    msgs.reverse()

    return MonitorImChatOut(
        id=int(row.id or 0),
        delivery_id=int(row.delivery_id),
        project_id=int(row.project_id),
        version=row.version,
        channel_id=row.channel_id,
        provider=row.provider,
        chat_id=row.chat_id,
        chat_name=row.chat_name,
        invited_members=[str(x) for x in invited],
        status=row.status,
        notified_received_at=row.notified_received_at,
        notified_done_at=row.notified_done_at,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
        messages=[
            MonitorImMessageOut(
                id=int(m.id or 0),
                chat_row_id=int(m.chat_row_id),
                direction=m.direction,
                external_msg_id=m.external_msg_id,
                sender_im_id=m.sender_im_id,
                sender_name=m.sender_name,
                msg_type=m.msg_type,
                content=m.content,
                mentioned_bot=bool(m.mentioned_bot),
                linked_req_id=m.linked_req_id,
                agent_status=m.agent_status,
                created_at=m.created_at,
            )
            for m in msgs
        ],
    )


def _require_project(session: Session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _clear_other_defaults(session: Session, *, exclude_id: int | None = None) -> None:
    rows = list(
        session.exec(select(ImChannel).where(ImChannel.is_default == True)).all()  # noqa: E712
    )
    for row in rows:
        if exclude_id is not None and row.id == exclude_id:
            continue
        row.is_default = False
        session.add(row)


# ---------------------------------------------------------------------------
# Global IM Channels (/api/im-channels) — REQ-IM-002
# ---------------------------------------------------------------------------


@router.get("/api/im-channels", response_model=List[ImChannelOut])
def list_im_channels(
    session: Session = Depends(get_session),
) -> list[ImChannelOut]:
    rows = list(
        session.exec(
            select(ImChannel).order_by(col(ImChannel.is_default).desc(), col(ImChannel.id).asc())
        ).all()
    )
    return [_channel_out(r) for r in rows]


@router.post("/api/im-channels", response_model=ImChannelOut, status_code=status.HTTP_201_CREATED)
def create_im_channel(
    body: ImChannelCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> ImChannelOut:
    require_admin(request)
    if body.provider not in list_supported_providers():
        raise HTTPException(
            status_code=422,
            detail=f"当前版本暂未实现 {body.provider} 适配器，已支持：{', '.join(list_supported_providers())}",
        )
    now = _utcnow()
    if body.is_default:
        _clear_other_defaults(session)
    row = ImChannel(
        name=body.name.strip(),
        provider=body.provider,
        base_url=body.base_url.strip(),
        app_id=body.app_id.strip(),
        app_secret=body.app_secret.strip(),
        callback_secret=body.callback_secret.strip(),
        public_base_url=body.public_base_url.strip(),
        extra_config_json=json.dumps(body.extra_config or {}, ensure_ascii=False),
        is_enabled=bool(body.is_enabled),
        is_default=bool(body.is_default),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _channel_out(row)


@router.put("/api/im-channels/{channel_id}", response_model=ImChannelOut)
def update_im_channel(
    channel_id: int,
    body: ImChannelUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> ImChannelOut:
    require_admin(request)
    row = session.get(ImChannel, channel_id)
    if row is None:
        raise HTTPException(status_code=404, detail="IM channel not found")

    fields = body.model_fields_set
    if "provider" in fields and body.provider is not None:
        if body.provider not in list_supported_providers():
            raise HTTPException(
                status_code=422,
                detail=f"当前版本暂未实现 {body.provider} 适配器",
            )
        row.provider = body.provider
    if "name" in fields and body.name is not None:
        row.name = body.name.strip()
    if "base_url" in fields and body.base_url is not None:
        row.base_url = body.base_url.strip()
    if "app_id" in fields and body.app_id is not None:
        row.app_id = body.app_id.strip()
    if "app_secret" in fields and body.app_secret is not None and body.app_secret.strip():
        row.app_secret = body.app_secret.strip()
    if "callback_secret" in fields and body.callback_secret is not None and body.callback_secret.strip():
        row.callback_secret = body.callback_secret.strip()
    if "public_base_url" in fields and body.public_base_url is not None:
        row.public_base_url = body.public_base_url.strip()
    if "extra_config" in fields and body.extra_config is not None:
        row.extra_config_json = json.dumps(body.extra_config, ensure_ascii=False)
    if "is_enabled" in fields and body.is_enabled is not None:
        row.is_enabled = bool(body.is_enabled)
    if "is_default" in fields and body.is_default is not None:
        if body.is_default:
            _clear_other_defaults(session, exclude_id=channel_id)
        row.is_default = bool(body.is_default)

    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _channel_out(row)


@router.delete("/api/im-channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_im_channel(
    channel_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    require_admin(request)
    row = session.get(ImChannel, channel_id)
    if row is None:
        raise HTTPException(status_code=404, detail="IM channel not found")

    # Clear references on monitor configs / chats before deleting
    for cfg in session.exec(select(MonitorConfig).where(MonitorConfig.im_channel_id == channel_id)).all():
        cfg.im_channel_id = None
        session.add(cfg)
    for chat in session.exec(select(MonitorImChat).where(MonitorImChat.channel_id == channel_id)).all():
        chat.channel_id = None
        session.add(chat)
    session.delete(row)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/api/im-channels/{channel_id}/test", response_model=ImChannelTestOut)
def test_im_channel(
    channel_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ImChannelTestOut:
    require_admin(request)
    row = session.get(ImChannel, channel_id)
    if row is None:
        raise HTTPException(status_code=404, detail="IM channel not found")
    try:
        provider = get_im_provider(row)
        ok, msg = provider.test_connection()
        return ImChannelTestOut(ok=ok, message=msg)
    except ImError as exc:
        return ImChannelTestOut(ok=False, message=str(exc))


# ---------------------------------------------------------------------------
# Project Member Roster (/api/projects/{project_id}/members) — REQ-IM-003
# ---------------------------------------------------------------------------


@router.get("/api/projects/{project_id}/members", response_model=List[ProjectMemberOut])
def list_project_members(
    project_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> list[ProjectMemberOut]:
    project = _require_project(session, project_id)
    if config.AUTH_ENABLED and not is_admin(request) and not bool(project.is_public):
        raise HTTPException(status_code=404, detail="Project not found")
    rows = list(
        session.exec(
            select(ProjectMember)
            .where(ProjectMember.project_id == project_id)
            .order_by(col(ProjectMember.id).asc())
        ).all()
    )
    return [_member_out(r) for r in rows]


@router.post(
    "/api/projects/{project_id}/members",
    response_model=ProjectMemberOut,
    status_code=status.HTTP_201_CREATED,
)
def create_project_member(
    project_id: int,
    body: ProjectMemberCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectMemberOut:
    require_admin(request)
    _require_project(session, project_id)
    now = _utcnow()
    row = ProjectMember(
        project_id=project_id,
        name=body.name.strip(),
        role=body.role,
        im_provider=body.im_provider,
        im_user_id=body.im_user_id.strip(),
        im_account=body.im_account.strip(),
        auto_invite_to_group=bool(body.auto_invite_to_group),
        platform_user_id=body.platform_user_id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _member_out(row)


@router.put("/api/projects/{project_id}/members/{member_id}", response_model=ProjectMemberOut)
def update_project_member(
    project_id: int,
    member_id: int,
    body: ProjectMemberUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectMemberOut:
    require_admin(request)
    _require_project(session, project_id)
    row = session.get(ProjectMember, member_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(status_code=404, detail="Project member not found")

    fields = body.model_fields_set
    if "name" in fields and body.name is not None:
        row.name = body.name.strip()
    if "role" in fields and body.role is not None:
        row.role = body.role
    if "im_provider" in fields and body.im_provider is not None:
        row.im_provider = body.im_provider
    if "im_user_id" in fields and body.im_user_id is not None:
        row.im_user_id = body.im_user_id.strip()
    if "im_account" in fields and body.im_account is not None:
        row.im_account = body.im_account.strip()
    if "auto_invite_to_group" in fields and body.auto_invite_to_group is not None:
        row.auto_invite_to_group = bool(body.auto_invite_to_group)
    if "platform_user_id" in fields:
        row.platform_user_id = body.platform_user_id

    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _member_out(row)


@router.delete(
    "/api/projects/{project_id}/members/{member_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_project_member(
    project_id: int,
    member_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    require_admin(request)
    _require_project(session, project_id)
    row = session.get(ProjectMember, member_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(status_code=404, detail="Project member not found")
    session.delete(row)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Delivery IM Chat Status & Manual Retry (/api/req-monitor/deliveries/{id}/...) — REQ-IM-004
# ---------------------------------------------------------------------------


def _get_scoped_delivery(request: Request, session: Session, delivery_id: int) -> MonitorDelivery:
    delivery = session.get(MonitorDelivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail="Monitor delivery not found in project")
    pid = request_project_id(request)
    if pid is not None and delivery.project_id != pid:
        raise HTTPException(status_code=404, detail="Monitor delivery not found in project")
    return delivery


@router.get(
    "/api/req-monitor/deliveries/{delivery_id}/im-chat",
    response_model=Optional[MonitorImChatOut],
)
def get_delivery_im_chat(
    delivery_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> MonitorImChatOut | None:
    _get_scoped_delivery(request, session, delivery_id)
    chat = session.exec(
        select(MonitorImChat).where(MonitorImChat.delivery_id == delivery_id)
    ).first()
    if chat is None:
        return None
    return _chat_out(session, chat)


@router.post(
    "/api/req-monitor/deliveries/{delivery_id}/im-notify",
    response_model=MonitorImNotifyOut,
)
def trigger_delivery_im_notify(
    delivery_id: int,
    body: MonitorImNotifyIn,
    request: Request,
    session: Session = Depends(get_session),
) -> MonitorImNotifyOut:
    delivery = _get_scoped_delivery(request, session, delivery_id)
    cfg = session.exec(
        select(MonitorConfig).where(MonitorConfig.project_id == delivery.project_id)
    ).first()

    stage = body.stage
    if stage == "auto":
        stage = "completed" if delivery.status == "DONE" else "received"

    if stage == "received":
        ok, msg = notify_delivery_received(
            session, delivery=delivery, config_row=cfg, force=body.force
        )
    else:
        ok, msg = notify_delivery_completed(
            session, delivery=delivery, config_row=cfg, force=body.force
        )

    chat = session.exec(
        select(MonitorImChat).where(MonitorImChat.delivery_id == delivery_id)
    ).first()
    return MonitorImNotifyOut(
        ok=ok,
        message=msg,
        chat=_chat_out(session, chat) if chat is not None else None,
    )


# ---------------------------------------------------------------------------
# Phase 2 Inbound Webhook Skeleton (/api/im/callbacks/{provider}) — REQ-IM-006
# ---------------------------------------------------------------------------


@router.post("/api/im/callbacks/{provider}")
async def im_event_callback(
    provider: str,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    provider_slug = provider.strip().lower()
    if provider_slug not in list_supported_providers():
        raise HTTPException(status_code=404, detail=f"Unsupported IM provider: {provider_slug}")

    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8") or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    channels = list(
        session.exec(
            select(ImChannel)
            .where(ImChannel.provider == provider_slug, ImChannel.is_enabled == True)  # noqa: E712
            .order_by(col(ImChannel.is_default).desc(), col(ImChannel.id).asc())
        ).all()
    )
    if not channels:
        raise HTTPException(status_code=404, detail="No enabled IM channel for provider")

    matched_channel: ImChannel | None = None
    matched_provider_obj = None
    for ch in channels:
        prov_obj = get_im_provider(ch)
        if prov_obj.verify_callback(request.headers, raw_body, ch.callback_secret):
            matched_channel = ch
            matched_provider_obj = prov_obj
            break

    if matched_channel is None or matched_provider_obj is None:
        raise HTTPException(status_code=401, detail="Invalid IM callback signature")

    # URL verification handshake (WPS / Feishu style)
    if isinstance(payload, dict) and payload.get("challenge") is not None:
        return {"challenge": payload["challenge"]}

    incoming = matched_provider_obj.parse_callback_event(payload)
    if incoming is None:
        return {"ok": True, "recorded": False, "reason": "non_message_event"}

    chat = session.exec(
        select(MonitorImChat).where(
            MonitorImChat.provider == provider_slug,
            MonitorImChat.chat_id == incoming.chat_id,
        )
    ).first()
    if chat is None:
        return {"ok": True, "recorded": False, "reason": "unknown_chat"}

    if incoming.external_msg_id:
        existing = session.exec(
            select(MonitorImMessage).where(
                MonitorImMessage.chat_row_id == chat.id,
                MonitorImMessage.external_msg_id == incoming.external_msg_id,
            )
        ).first()
        if existing is not None:
            return {"ok": True, "recorded": False, "reason": "duplicate", "message_id": existing.id}

    msg_row = MonitorImMessage(
        chat_row_id=int(chat.id or 0),
        direction="inbound",
        external_msg_id=incoming.external_msg_id or None,
        sender_im_id=incoming.sender_im_id,
        sender_name=incoming.sender_name,
        msg_type=incoming.raw_event_type or "user_message",
        content=incoming.content,
        mentioned_bot=bool(incoming.mentioned_bot),
        agent_status="pending",
        created_at=_utcnow(),
    )
    session.add(msg_row)
    session.commit()
    session.refresh(msg_row)
    return {"ok": True, "recorded": True, "message_id": msg_row.id}
