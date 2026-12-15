"""SQLModel entity for multi-scope, multi-module Agent configuration (REQ-AGT-CFG-001)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Index
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AgentConfig(SQLModel, table=True):
    """Agent configuration scoped by optional project_id (NULL = system global) and module_key.

    Built-in module keys:
    - ``global``: default fallback agent for all modules within its scope (system or project)
    - ``requirement_analysis``: requirement analysis & IM group interaction agent
    - ``case_generation``: test plan & test case generation / agent chat
    """

    __tablename__ = "agent_configs"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    # NULL = system-wide global configuration; non-null = project-specific override
    project_id: Optional[int] = Field(default=None, foreign_key="projects.id", index=True)
    module_key: str = Field(default="global", index=True)
    runtime_type: str = Field(default="dsh", index=True)  # dsh | (extensible)
    is_enabled: bool = Field(default=True, index=True)

    # Connection & runtime parameters (blank / None inherits from parent scope or env)
    base_url: str = Field(default="")
    api_token: str = Field(default="")
    agent_preset: str = Field(default="")
    default_model: str = Field(default="")
    first_token_timeout_sec: Optional[int] = Field(default=None)
    stall_timeout_sec: Optional[int] = Field(default=None)
    max_concurrent: Optional[int] = Field(default=None)

    # Per-agent Skill & Prompt bindings
    skills_json: str = Field(default="[]")
    prompt_template_id: Optional[int] = Field(default=None, foreign_key="prompt_templates.id", index=True)
    system_prompt: str = Field(default="")
    extra_config_json: str = Field(default="{}")
    dshhub_space_id: Optional[int] = Field(default=None, foreign_key="dshhub_spaces.id", index=True)

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow, sa_column_kwargs={"onupdate": _utcnow})

    __table_args__ = (
        Index("ix_agent_configs_project_module", "project_id", "module_key"),
    )
