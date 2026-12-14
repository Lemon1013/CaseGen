from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ModelCreate(BaseModel):
    name: str
    base_url: str
    api_key: str
    model_name: str
    protocol: Literal["chat_completions", "responses"] = "chat_completions"
    is_default: bool = False


class ModelUpdate(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model_name: Optional[str] = None
    protocol: Optional[Literal["chat_completions", "responses"]] = None
    is_default: Optional[bool] = None


class ModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    base_url: str
    api_key: str
    model_name: str
    protocol: str = "chat_completions"
    is_default: bool
    created_at: datetime
    updated_at: datetime


class ModelPingOut(BaseModel):
    ok: bool = True
    content: str = Field(default="")


class DiscoveredModelItem(BaseModel):
    id: str
    owned_by: str = ""


class ModelDiscoverIn(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model_id: Optional[int] = None


class ModelDiscoverOut(BaseModel):
    models: list[DiscoveredModelItem] = Field(default_factory=list)
    total: int = 0


class ModelBatchItemIn(BaseModel):
    name: str = ""
    model_name: str
    is_default: bool = False


class ModelBatchCreateIn(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    source_model_id: Optional[int] = None
    protocol: Literal["chat_completions", "responses"] = "chat_completions"
    items: list[ModelBatchItemIn] = Field(default_factory=list, max_length=200)
    skip_existing: bool = True


class ModelBatchCreateOut(BaseModel):
    created: list[ModelOut] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
