from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel

SettingSource = Literal["database", "env", "default"]


class DshEnvDefaultsOut(BaseModel):
    dsh_base_url: str
    has_dsh_api_token: bool
    agent_enabled: bool
    agent_preset: str
    agent_first_token_timeout_sec: int
    agent_stall_timeout_sec: int


class DshSettingsOut(BaseModel):
    dsh_base_url: str
    has_dsh_api_token: bool
    agent_enabled: bool
    agent_preset: str
    agent_first_token_timeout_sec: int
    agent_stall_timeout_sec: int
    sources: Dict[str, SettingSource]
    env_defaults: DshEnvDefaultsOut
    has_overrides: bool
    updated_at: Optional[datetime] = None


class DshSettingsUpdate(BaseModel):
    dsh_base_url: Optional[str] = None
    dsh_api_token: Optional[str] = None
    clear_dsh_api_token: bool = False
    agent_enabled: Optional[bool] = None
    agent_preset: Optional[str] = None
    agent_first_token_timeout_sec: Optional[int] = None
    agent_stall_timeout_sec: Optional[int] = None


class DshConnectionTestRequest(BaseModel):
    dsh_base_url: Optional[str] = None
    dsh_api_token: Optional[str] = None
    clear_dsh_api_token: bool = False


class DshPresetItemOut(BaseModel):
    id: str
    name: Optional[str] = None
    description: Optional[str] = None
    is_default: bool = False


class DshModelItemOut(BaseModel):
    id: str
    provider: Optional[str] = None
    name: Optional[str] = None
    is_default: bool = False


class DshConnectionTestOut(BaseModel):
    ok: bool
    message: str
    category: Optional[str] = None
    http_status: Optional[int] = None
    latency_ms: int = 0
    presets: List[DshPresetItemOut] = []
    models: List[DshModelItemOut] = []
    default_model: Optional[str] = None
