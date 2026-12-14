"""Pydantic v2 schemas for IM bot channels, project members, and delivery group chats."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


IM_PROVIDER_LITERAL = Literal["wps", "wecom", "feishu", "dingtalk"]
MEMBER_ROLE_LITERAL = Literal["owner", "pm", "dev", "qa"]


class ImChannelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: IM_PROVIDER_LITERAL = "wps"
    base_url: str = Field(default="", max_length=500)
    app_id: str = Field(default="", max_length=200)
    app_secret: str = Field(default="", max_length=500)
    callback_secret: str = Field(default="", max_length=500)
    public_base_url: str = Field(default="", max_length=500)
    extra_config: Dict[str, Any] = Field(default_factory=dict)
    is_enabled: bool = True
    is_default: bool = False


class ImChannelUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    provider: Optional[IM_PROVIDER_LITERAL] = None
    base_url: Optional[str] = Field(default=None, max_length=500)
    app_id: Optional[str] = Field(default=None, max_length=200)
    app_secret: Optional[str] = Field(default=None, max_length=500)
    callback_secret: Optional[str] = Field(default=None, max_length=500)
    public_base_url: Optional[str] = Field(default=None, max_length=500)
    extra_config: Optional[Dict[str, Any]] = None
    is_enabled: Optional[bool] = None
    is_default: Optional[bool] = None


class ImChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    provider: str
    base_url: str = ""
    app_id: str = ""
    has_app_secret: bool = False
    has_callback_secret: bool = False
    public_base_url: str = ""
    extra_config: Dict[str, Any] = Field(default_factory=dict)
    is_enabled: bool = True
    is_default: bool = False
    callback_endpoint: str = "/api/im/callbacks/wps"
    created_at: datetime
    updated_at: datetime


class ImChannelTestOut(BaseModel):
    ok: bool
    message: str


class ProjectMemberCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: MEMBER_ROLE_LITERAL = "qa"
    im_provider: IM_PROVIDER_LITERAL = "wps"
    im_user_id: str = Field(min_length=1, max_length=200)
    im_account: str = Field(default="", max_length=200)
    auto_invite_to_group: bool = True
    platform_user_id: Optional[int] = Field(default=None, ge=1)


class ProjectMemberUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    role: Optional[MEMBER_ROLE_LITERAL] = None
    im_provider: Optional[IM_PROVIDER_LITERAL] = None
    im_user_id: Optional[str] = Field(default=None, min_length=1, max_length=200)
    im_account: Optional[str] = Field(default=None, max_length=200)
    auto_invite_to_group: Optional[bool] = None
    platform_user_id: Optional[int] = Field(default=None, ge=1)


class ProjectMemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    role: str
    im_provider: str
    im_user_id: str
    im_account: str = ""
    auto_invite_to_group: bool = True
    platform_user_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime


class MonitorImMessageOut(BaseModel):
    id: int
    chat_row_id: int
    direction: str
    external_msg_id: Optional[str] = None
    sender_im_id: str = ""
    sender_name: str = ""
    msg_type: str = ""
    content: str = ""
    mentioned_bot: bool = False
    linked_req_id: Optional[int] = None
    agent_status: str = "ignored"
    created_at: datetime


class MonitorImChatOut(BaseModel):
    id: int
    delivery_id: int
    project_id: int
    version: str
    channel_id: Optional[int] = None
    provider: str
    chat_id: str = ""
    chat_name: str = ""
    invited_members: List[str] = Field(default_factory=list)
    status: str
    notified_received_at: Optional[datetime] = None
    notified_done_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    messages: List[MonitorImMessageOut] = Field(default_factory=list)


class MonitorImNotifyIn(BaseModel):
    stage: Literal["auto", "received", "completed"] = "auto"
    force: bool = True


class MonitorImNotifyOut(BaseModel):
    ok: bool
    message: str
    chat: Optional[MonitorImChatOut] = None
