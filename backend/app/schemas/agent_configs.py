"""Pydantic v2 schemas for multi-project, multi-module Agent Config management (REQ-AGT-CFG-003)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class AgentModuleMeta(BaseModel):
    key: str
    label: str
    description: str


class AgentSkillMeta(BaseModel):
    name: str
    description: str
    path: str


class AgentEnvDefaultsOut(BaseModel):
    agent_enabled: bool = True
    dsh_base_url: str = ""
    has_dsh_api_token: bool = False
    agent_preset: str = ""
    first_token_timeout_sec: int = 600
    stall_timeout_sec: int = 300
    max_concurrent: int = 4
    skills_dir: str = ".agents/skills"


class AgentConfigMetaOut(BaseModel):
    modules: List[AgentModuleMeta] = Field(default_factory=list)
    skills: List[AgentSkillMeta] = Field(default_factory=list)
    env_defaults: AgentEnvDefaultsOut


class AgentConfigCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    project_id: Optional[int] = Field(default=None, ge=1)
    module_key: str = Field(default="global", min_length=1, max_length=64)
    runtime_type: str = Field(default="dsh", min_length=1, max_length=32)
    is_enabled: bool = True

    base_url: str = Field(default="", max_length=500)
    api_token: str = Field(default="", max_length=500)
    agent_preset: str = Field(default="", max_length=200)
    default_model: str = Field(default="", max_length=200)
    first_token_timeout_sec: Optional[int] = Field(default=None, ge=30, le=3600)
    stall_timeout_sec: Optional[int] = Field(default=None, ge=10, le=3600)
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=64)

    skills: List[str] = Field(default_factory=list)
    prompt_template_id: Optional[int] = Field(default=None, ge=1)
    system_prompt: str = Field(default="", max_length=20000)
    extra_config: Dict[str, Any] = Field(default_factory=dict)


class AgentConfigUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    runtime_type: Optional[str] = Field(default=None, min_length=1, max_length=32)
    is_enabled: Optional[bool] = None

    base_url: Optional[str] = Field(default=None, max_length=500)
    api_token: Optional[str] = Field(default=None, max_length=500)
    clear_api_token: Optional[bool] = None
    agent_preset: Optional[str] = Field(default=None, max_length=200)
    default_model: Optional[str] = Field(default=None, max_length=200)
    first_token_timeout_sec: Optional[int] = Field(default=None, ge=30, le=3600)
    stall_timeout_sec: Optional[int] = Field(default=None, ge=10, le=3600)
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=64)

    skills: Optional[List[str]] = None
    prompt_template_id: Optional[int] = Field(default=None, ge=1)
    system_prompt: Optional[str] = Field(default=None, max_length=20000)
    extra_config: Optional[Dict[str, Any]] = None


class AgentConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    project_id: Optional[int] = None
    project_name: Optional[str] = None
    module_key: str
    module_label: str
    runtime_type: str = "dsh"
    is_enabled: bool = True

    base_url: str = ""
    has_api_token: bool = False
    agent_preset: str = ""
    default_model: str = ""
    first_token_timeout_sec: Optional[int] = None
    stall_timeout_sec: Optional[int] = None
    max_concurrent: Optional[int] = None

    skills: List[str] = Field(default_factory=list)
    prompt_template_id: Optional[int] = None
    prompt_template_name: Optional[str] = None
    system_prompt: str = ""
    extra_config: Dict[str, Any] = Field(default_factory=dict)
    dshhub_space_id: Optional[int] = None
    dshhub_space_slug: Optional[str] = None

    created_at: datetime
    updated_at: datetime


class EffectiveAgentConfigOut(BaseModel):
    project_id: Optional[int] = None
    module_key: str
    module_label: str
    runtime_type: str = "dsh"
    base_url: str = ""
    has_api_token: bool = False
    agent_preset: str = ""
    default_model: str = ""
    first_token_timeout_sec: int = 600
    stall_timeout_sec: int = 300
    max_concurrent: int = 4
    skills: List[str] = Field(default_factory=list)
    prompt_template_id: Optional[int] = None
    prompt_template_name: Optional[str] = None
    system_prompt: str = ""
    extra_config: Dict[str, Any] = Field(default_factory=dict)
    resolved_from: List[Dict[str, Any]] = Field(default_factory=list)


class AgentConfigTestOut(BaseModel):
    ok: bool
    message: str


class AgentRuntimeInspectIn(BaseModel):
    config_id: Optional[int] = Field(default=None, ge=1)
    project_id: Optional[int] = Field(default=None, ge=1)
    module_key: str = Field(default="global", max_length=64)
    base_url: Optional[str] = Field(default=None, max_length=500)
    api_token: Optional[str] = Field(default=None, max_length=500)


class AgentRuntimeInspectOut(BaseModel):
    base_url: str = ""
    system_status: Dict[str, Any] = Field(default_factory=dict)
    default_model: str = ""
    models: List[Dict[str, Any]] = Field(default_factory=list)
    providers: List[Dict[str, Any]] = Field(default_factory=list)
    presets: List[Dict[str, Any]] = Field(default_factory=list)
