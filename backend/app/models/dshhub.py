"""SQLModel entities for DshHub dynamic Agent space provisioning (REQ-DSHHUB-001)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DshHubSettings(SQLModel, table=True):
    """Singleton global DshHub console connection settings (id=1)."""

    __tablename__ = "dshhub_settings"

    id: Optional[int] = Field(default=1, primary_key=True)
    console_url: str = Field(default="")
    management_token: str = Field(default="")  # dshm_... (masked on read)
    management_token_prefix: str = Field(default="")
    default_image: str = Field(default="")
    default_limits_json: str = Field(default="{}")
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})


class DshHubSpace(SQLModel, table=True):
    """Local ledger of dynamically provisioned DshHub service spaces.

    Persists the one-time ``dshk_`` data token returned on space creation so
    administrators can bind the space to any project/module AgentConfig at any time.
    """

    __tablename__ = "dshhub_spaces"

    id: Optional[int] = Field(default=None, primary_key=True)
    remote_space_id: str = Field(index=True, unique=True)
    name: str = Field(index=True)
    slug: str = Field(default="", index=True)
    status: str = Field(default="pending", index=True)  # pending | provisioning | ready | failed | deleting
    base_url: str = Field(default="")
    api_prefix: str = Field(default="/api/v1")
    data_token: str = Field(default="")  # dshk_... (masked on read)
    data_token_prefix: str = Field(default="")
    model_source: str = Field(default="")
    model_summary_json: str = Field(default="{}")
    model_key_hint: str = Field(default="")
    image: str = Field(default="")
    limits_json: str = Field(default="{}")
    instance_status: str = Field(default="")
    last_error: Optional[str] = Field(default=None)
    attempts: int = Field(default=0)
    poll_after_ms: int = Field(default=2000)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})
