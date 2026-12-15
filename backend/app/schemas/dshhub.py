"""Pydantic v2 schemas for DshHub dynamic Agent space management (REQ-DSHHUB-003)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class DshHubLimitsIn(BaseModel):
    cpus: Optional[int] = Field(default=None, ge=1, le=64)
    memory_mb: Optional[int] = Field(default=None, ge=128, le=262144)
    disk_mb: Optional[int] = Field(default=None, ge=512, le=1048576)


class DshHubSettingsUpdate(BaseModel):
    console_url: Optional[str] = Field(default=None, max_length=500)
    management_token: Optional[str] = Field(default=None, max_length=500)
    clear_management_token: Optional[bool] = None
    default_image: Optional[str] = Field(default=None, max_length=300)
    default_limits: Optional[DshHubLimitsIn] = None


class DshHubSettingsOut(BaseModel):
    console_url: str = ""
    has_management_token: bool = False
    management_token_prefix: str = ""
    default_image: str = ""
    default_limits: Dict[str, Any] = Field(default_factory=dict)
    updated_at: Optional[datetime] = None


class DshHubTestOut(BaseModel):
    ok: bool
    message: str


class DshHubCustomModelIn(BaseModel):
    provider: Literal["deepseek", "custom"] = "custom"
    protocol: Literal["anthropic", "openai"] = "openai"
    base_url: Optional[str] = Field(default=None, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    credential_ref: str = Field(default="CASEGEN_MODEL_KEY", max_length=120)
    api_key: str = Field(min_length=8, max_length=512)
    context_window: Optional[int] = Field(default=None, ge=1024, le=4_000_000)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=1_000_000)


class DshHubSpaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: Optional[str] = Field(default=None, max_length=32)
    image: Optional[str] = Field(default=None, max_length=300)
    key_label: str = Field(default="casegen", min_length=1, max_length=64)
    limits: Optional[DshHubLimitsIn] = None

    # Three model provisioning modes
    model_mode: Literal["default", "model_config", "custom"] = "default"
    model_config_id: Optional[int] = Field(default=None, ge=1)
    custom_model: Optional[DshHubCustomModelIn] = None

    # Optional immediate binding to an AgentConfig scope/module
    bind_project_id: Optional[int] = Field(default=None, ge=1)
    bind_module_key: Optional[str] = Field(default=None, max_length=64)


class DshHubSpaceBindingOut(BaseModel):
    agent_config_id: int
    name: str
    project_id: Optional[int] = None
    project_name: Optional[str] = None
    module_key: str


class DshHubSpaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    remote_space_id: str
    name: str
    slug: str = ""
    status: str
    base_url: str = ""
    api_prefix: str = "/api/v1"
    endpoint_url: str = ""
    has_data_token: bool = False
    data_token_prefix: str = ""
    model_source: str = ""
    model_summary: Dict[str, Any] = Field(default_factory=dict)
    model_key_hint: str = ""
    image: str = ""
    limits: Dict[str, Any] = Field(default_factory=dict)
    instance_status: str = ""
    last_error: Optional[str] = None
    attempts: int = 0
    poll_after_ms: int = 2000
    bindings: List[DshHubSpaceBindingOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class DshHubSpaceBindIn(BaseModel):
    project_id: Optional[int] = Field(default=None, ge=1)
    module_key: str = Field(default="global", min_length=1, max_length=64)
    config_name: Optional[str] = Field(default=None, max_length=120)


class DshHubSpaceBindOut(BaseModel):
    ok: bool = True
    message: str
    agent_config_id: int
    space: DshHubSpaceOut


class DshHubKeyCreateIn(BaseModel):
    label: str = Field(default="extra", min_length=1, max_length=64)
    set_as_default: bool = False


class DshHubKeyOut(BaseModel):
    id: str
    label: str = ""
    prefix: str = ""
    created_at: Optional[str] = None
    last_used_at: Optional[str] = None
    revoked_at: Optional[str] = None


class DshHubKeyCreatedOut(BaseModel):
    token: str
    token_prefix: str
    updated_bindings: int = 0


class DshWebModelItem(BaseModel):
    provider: str = ""
    id: str
    name: str = ""
    model_ref: str = ""
    is_default: bool = False


class DshWebProviderItem(BaseModel):
    id: str = ""
    name: str = ""
    raw: Dict[str, Any] = Field(default_factory=dict)


class DshWebPresetItem(BaseModel):
    id: str
    name: str = ""
    description: str = ""


class DshHubSpaceModelsOut(BaseModel):
    space_id: int
    endpoint_url: str
    system_status: Dict[str, Any] = Field(default_factory=dict)
    default_model: str = ""
    models: List[DshWebModelItem] = Field(default_factory=list)
    providers: List[DshWebProviderItem] = Field(default_factory=list)
    presets: List[DshWebPresetItem] = Field(default_factory=list)


class DshHubSetDefaultModelIn(BaseModel):
    provider: Optional[str] = Field(default=None, max_length=120)
    model: str = Field(min_length=1, max_length=200)
    sync_bound_configs: bool = True


class DshHubSetDefaultModelOut(BaseModel):
    ok: bool = True
    message: str
    default_model: str
    updated_bindings: int = 0
