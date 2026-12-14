"""SQLModel entities for IM bot channels, project member rosters, and monitor group chats."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Index, UniqueConstraint
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ImChannel(SQLModel, table=True):
    """Global IM bot channel configuration (e.g., WPS IM; extensible to WeCom/Feishu/DingTalk)."""

    __tablename__ = "im_channels"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    provider: str = Field(default="wps", index=True)
    base_url: str = Field(default="")
    app_id: str = Field(default="")
    app_secret: str = Field(default="")
    callback_secret: str = Field(default="")
    public_base_url: str = Field(default="")
    extra_config_json: str = Field(default="{}")
    is_enabled: bool = Field(default=True, index=True)
    is_default: bool = Field(default=False, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class ProjectMember(SQLModel, table=True):
    """Project-scoped personnel roster used for automatic IM group invitations."""

    __tablename__ = "project_members"

    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    name: str
    role: str = Field(default="qa", index=True)  # owner | pm | dev | qa
    im_provider: str = Field(default="wps", index=True)
    im_user_id: str = Field(default="", index=True)
    im_account: str = Field(default="")
    auto_invite_to_group: bool = Field(default=True, index=True)
    platform_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_project_members_project_provider", "project_id", "im_provider"),
    )


class MonitorImChat(SQLModel, table=True):
    """Idempotent 1:1 binding between a MonitorDelivery version and its IM group chat."""

    __tablename__ = "monitor_im_chats"

    id: Optional[int] = Field(default=None, primary_key=True)
    delivery_id: int = Field(foreign_key="monitor_deliveries.id", unique=True, index=True)
    project_id: int = Field(foreign_key="projects.id", index=True)
    version: str = Field(index=True)
    channel_id: Optional[int] = Field(default=None, foreign_key="im_channels.id", index=True)
    provider: str = Field(default="wps", index=True)
    chat_id: str = Field(default="", index=True)
    chat_name: str = Field(default="")
    invited_members_json: str = Field(default="[]")
    status: str = Field(default="creating", index=True)  # creating | active | failed | archived
    notified_received_at: Optional[datetime] = Field(default=None)
    notified_done_at: Optional[datetime] = Field(default=None)
    last_error: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_monitor_im_chats_project_version", "project_id", "version"),
    )


class MonitorImMessage(SQLModel, table=True):
    """Audit log for outbound notifications and Phase 2 inbound group messages for Agent ingestion."""

    __tablename__ = "monitor_im_messages"

    id: Optional[int] = Field(default=None, primary_key=True)
    chat_row_id: int = Field(foreign_key="monitor_im_chats.id", index=True)
    direction: str = Field(default="outbound", index=True)  # outbound | inbound
    external_msg_id: Optional[str] = Field(default=None, index=True)
    sender_im_id: str = Field(default="")
    sender_name: str = Field(default="")
    msg_type: str = Field(default="version_received", index=True)
    content: str = Field(default="")
    mentioned_bot: bool = Field(default=False, index=True)
    linked_req_id: Optional[int] = Field(default=None, foreign_key="requirements.id", index=True)
    agent_status: str = Field(default="ignored", index=True)  # pending | processed | ignored
    created_at: datetime = Field(default_factory=_utcnow)

    __table_args__ = (
        UniqueConstraint("chat_row_id", "external_msg_id", name="uq_monitor_im_messages_chat_ext_id"),
    )
