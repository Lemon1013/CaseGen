"""Requirement monitor IM group lifecycle & two-stage notification orchestrator (REQ-IM-004)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, col, select

from app.models.entities import Project
from app.models.im import ImChannel, MonitorImChat, MonitorImMessage, ProjectMember
from app.models.req_monitor import MonitorConfig, MonitorDelivery
from app.services.im.base import ImError, get_im_provider, redact_im_error


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def resolve_im_channel(session: Session, config_row: MonitorConfig | None) -> ImChannel | None:
    if config_row and config_row.im_channel_id:
        ch = session.get(ImChannel, config_row.im_channel_id)
        if ch is not None and ch.is_enabled:
            return ch
    default_ch = session.exec(
        select(ImChannel)
        .where(ImChannel.is_enabled == True, ImChannel.is_default == True)  # noqa: E712
        .order_by(col(ImChannel.id).desc())
    ).first()
    if default_ch is not None:
        return default_ch
    return session.exec(
        select(ImChannel)
        .where(ImChannel.is_enabled == True)  # noqa: E712
        .order_by(col(ImChannel.id).desc())
    ).first()


def _should_notify(
    delivery: MonitorDelivery,
    config_row: MonitorConfig | None,
    *,
    force: bool = False,
) -> tuple[bool, str]:
    if force:
        return True, ""
    if config_row is None or not config_row.im_notify_enabled:
        return False, "项目未开启 IM 群聊通知"
    if delivery.trigger_source == "manual_upload" and not config_row.im_notify_on_manual_upload:
        return False, "手动上传默认不触发 IM 通知"
    return True, ""


def _render_group_name(
    template: str | None,
    *,
    project_name: str,
    version: str,
) -> str:
    tpl = (template or "").strip() or "[{project_name}] {version} 需求分析群"
    try:
        return tpl.format(project_name=project_name, version=version)[:100]
    except Exception:  # noqa: BLE001
        return f"[{project_name}] {version} 需求分析群"[:100]


def _get_auto_invite_member_ids(session: Session, project_id: int, provider: str) -> list[str]:
    rows = list(
        session.exec(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.im_provider == provider,
                ProjectMember.auto_invite_to_group == True,  # noqa: E712
            )
        ).all()
    )
    return list(dict.fromkeys(r.im_user_id.strip() for r in rows if (r.im_user_id or "").strip()))


def _ensure_delivery_group(
    session: Session,
    *,
    delivery: MonitorDelivery,
    config_row: MonitorConfig | None,
    channel: ImChannel,
) -> MonitorImChat:
    """Idempotently create or reuse the version's IM group chat."""
    now = _utcnow()
    chat = session.exec(
        select(MonitorImChat).where(MonitorImChat.delivery_id == delivery.id)
    ).first()
    if chat is not None and chat.chat_id and chat.status == "active":
        return chat

    project = session.get(Project, delivery.project_id)
    project_name = project.name if project else f"项目#{delivery.project_id}"
    group_name = _render_group_name(
        config_row.im_group_name_template if config_row else None,
        project_name=project_name,
        version=delivery.version,
    )
    member_ids = _get_auto_invite_member_ids(session, delivery.project_id, channel.provider)

    if chat is None:
        chat = MonitorImChat(
            delivery_id=int(delivery.id or 0),
            project_id=delivery.project_id,
            version=delivery.version,
            channel_id=channel.id,
            provider=channel.provider,
            chat_name=group_name,
            status="creating",
            created_at=now,
            updated_at=now,
        )
        session.add(chat)
        session.flush()

    provider = get_im_provider(channel)
    res = provider.create_group(
        name=group_name,
        member_ids=member_ids,
        description=f"CaseGen 需求监控自动创建 · 项目：{project_name} · 版本：{delivery.version}",
    )
    chat.channel_id = channel.id
    chat.provider = channel.provider
    chat.chat_id = res.chat_id
    chat.chat_name = res.chat_name
    chat.invited_members_json = json.dumps(res.invited_member_ids, ensure_ascii=False)
    chat.status = "active"
    chat.last_error = None
    chat.updated_at = _utcnow()
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def _record_outbound_message(
    session: Session,
    *,
    chat: MonitorImChat,
    msg_type: str,
    content: str,
    external_msg_id: str,
) -> None:
    session.add(
        MonitorImMessage(
            chat_row_id=int(chat.id or 0),
            direction="outbound",
            external_msg_id=external_msg_id or None,
            sender_im_id="bot",
            sender_name="CaseGen 需求监控机器人",
            msg_type=msg_type,
            content=content,
            mentioned_bot=False,
            agent_status="ignored",
            created_at=_utcnow(),
        )
    )
    session.commit()


def _mark_chat_failed(
    session: Session,
    *,
    delivery: MonitorDelivery,
    channel: ImChannel | None,
    error_text: str,
) -> None:
    now = _utcnow()
    safe_err = redact_im_error(error_text)
    chat = session.exec(
        select(MonitorImChat).where(MonitorImChat.delivery_id == delivery.id)
    ).first()
    if chat is None:
        chat = MonitorImChat(
            delivery_id=int(delivery.id or 0),
            project_id=delivery.project_id,
            version=delivery.version,
            channel_id=channel.id if channel else None,
            provider=channel.provider if channel else "wps",
            status="failed",
            last_error=safe_err,
            created_at=now,
            updated_at=now,
        )
    else:
        if not chat.chat_id:
            chat.status = "failed"
        chat.last_error = safe_err
        chat.updated_at = now
    session.add(chat)
    session.commit()


def notify_delivery_received(
    session: Session,
    *,
    delivery: MonitorDelivery,
    config_row: MonitorConfig | None,
    force: bool = False,
) -> tuple[bool, str]:
    """Stage 1 IM hook: create version group, invite project members & announce version arrival."""
    ok_check, reason = _should_notify(delivery, config_row, force=force)
    if not ok_check:
        return False, reason

    channel = resolve_im_channel(session, config_row)
    if channel is None:
        return False, "未配置已启用的全局 IM 机器人通道"

    try:
        chat = _ensure_delivery_group(
            session, delivery=delivery, config_row=config_row, channel=channel
        )
        if chat.notified_received_at is not None and not force:
            return True, f"群聊 {chat.chat_id} 已发送过版本接收通知（幂等跳过）"

        project = session.get(Project, delivery.project_id)
        project_name = project.name if project else f"项目#{delivery.project_id}"
        title = f"📦 收到新版本交付：{project_name} {delivery.version}"
        body = (
            f"已检测到版本 **{delivery.version}** 交付包（`{delivery.archive_filename or '未命名'}`），"
            "正在自动解包文档、执行章节 Diff 与 AI 需求分析。\n"
            "分析完成后将把版本需求分析链接推送至本群，请稍候。"
        )
        provider = get_im_provider(channel)
        sent = provider.send_message(chat_id=chat.chat_id, title=title, content_md=body)
        chat.notified_received_at = _utcnow()
        chat.last_error = None
        chat.updated_at = _utcnow()
        session.add(chat)
        _record_outbound_message(
            session,
            chat=chat,
            msg_type="version_received",
            content=f"{title}\n{body}",
            external_msg_id=sent.external_msg_id,
        )
        return True, f"已建群（{chat.chat_id}）并发送版本接收通知"
    except (ImError, Exception) as exc:  # noqa: BLE001
        _mark_chat_failed(session, delivery=delivery, channel=channel, error_text=str(exc))
        return False, f"IM 建群/接收通知失败（不阻塞主流程）: {redact_im_error(str(exc))}"


def notify_delivery_completed(
    session: Session,
    *,
    delivery: MonitorDelivery,
    config_row: MonitorConfig | None,
    force: bool = False,
) -> tuple[bool, str]:
    """Stage 2 IM hook: post analysis summary and clickable CaseGen version detail URL to the group."""
    ok_check, reason = _should_notify(delivery, config_row, force=force)
    if not ok_check:
        return False, reason

    channel = resolve_im_channel(session, config_row)
    if channel is None:
        return False, "未配置已启用的全局 IM 机器人通道"

    try:
        chat = _ensure_delivery_group(
            session, delivery=delivery, config_row=config_row, channel=channel
        )
        if chat.notified_done_at is not None and not force:
            return True, f"群聊 {chat.chat_id} 已发送过分析完成链接（幂等跳过）"

        project = session.get(Project, delivery.project_id)
        project_name = project.name if project else f"项目#{delivery.project_id}"
        try:
            counts: dict[str, Any] = json.loads(delivery.summary_counts_json or "{}")
        except (json.JSONDecodeError, TypeError):
            counts = {}

        public_root = (channel.public_base_url or "").strip().rstrip("/")
        version_path = (
            f"/versions/{delivery.platform_version_id}?project_id={delivery.project_id}"
            if delivery.platform_version_id
            else f"/req-monitor?project_id={delivery.project_id}"
        )
        analysis_url = f"{public_root}{version_path}" if public_root else version_path

        stat_parts = []
        for label, key in (
            ("首次接入", "first_import"),
            ("新增", "added"),
            ("变更", "modified"),
            ("延续(文档有改动)", "continued_doc_changed"),
            ("移除", "removed"),
            ("未关联变更", "unclaimed"),
            ("AI待确认", "ai_pending_confirm"),
        ):
            val = int(counts.get(key) or 0)
            if val > 0:
                stat_parts.append(f"{label} {val}")
        stat_line = "、".join(stat_parts) if stat_parts else "已完成同步"

        title = f"✅ 需求分析完成：{project_name} {delivery.version}"
        body = (
            f"版本 **{delivery.version}** 需求监控与文档比对已完成。\n"
            f"- 变更概览：{stat_line}\n"
            f"- 分析详情链接：{analysis_url}\n"
            "请各位团队成员点击链接核对需求汇总、文档 Diff 及待确认缺口。"
        )
        links = [("查看版本需求分析详情", analysis_url)] if public_root else []

        provider = get_im_provider(channel)
        sent = provider.send_message(
            chat_id=chat.chat_id,
            title=title,
            content_md=body,
            links=links,
        )
        chat.notified_done_at = _utcnow()
        chat.last_error = None
        chat.updated_at = _utcnow()
        session.add(chat)
        _record_outbound_message(
            session,
            chat=chat,
            msg_type="analysis_ready",
            content=f"{title}\n{body}",
            external_msg_id=sent.external_msg_id,
        )
        return True, f"已向群聊（{chat.chat_id}）发送需求分析完成链接"
    except (ImError, Exception) as exc:  # noqa: BLE001
        _mark_chat_failed(session, delivery=delivery, channel=channel, error_text=str(exc))
        return False, f"IM 完成通知发送失败（不阻塞主流程）: {redact_im_error(str(exc))}"
