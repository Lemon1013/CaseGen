"""Multi-project, multi-module Agent configuration resolver and instruction builder (REQ-AGT-CFG-002)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlmodel import Session, select

from app import config
from app.models.agent_config import AgentConfig
from app.models.entities import PromptTemplate
from app.services.agent_skills import find_skill, skill_prompt_prefix


BUILTIN_AGENT_MODULES: tuple[dict[str, str], ...] = (
    {
        "key": "global",
        "label": "默认全局 Agent",
        "description": "当前作用域下的默认兜底配置，所有未单独配置的模块自动继承此配置。",
    },
    {
        "key": "requirement_analysis",
        "label": "需求分析 Agent",
        "description": "负责需求监控解析、文档比对分析、群聊补充信息归集与存疑需求确认。",
    },
    {
        "key": "case_generation",
        "label": "方案用例生成 Agent",
        "description": "负责测试方案设计、Agent 多轮对话及测试用例结构化生成。",
    },
)

BUILTIN_MODULE_LABELS: dict[str, str] = {m["key"]: m["label"] for m in BUILTIN_AGENT_MODULES}


def agent_prompt(session: Session, template_id: int) -> PromptTemplate | None:
    """Shared agent configurations must never distribute a user's private prompt."""
    template = session.get(PromptTemplate, template_id)
    if template is None or template.visibility not in {"system", "shared"}:
        return None
    return template


def parse_skills_json(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return []
        return list(dict.fromkeys(str(item).strip() for item in parsed if str(item).strip()))
    except (json.JSONDecodeError, TypeError):
        return []


def parse_extra_config_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


@dataclass(slots=True)
class EffectiveAgentConfig:
    """Resolved runtime configuration after 4-level inheritance + environment fallback."""

    project_id: Optional[int]
    module_key: str
    runtime_type: str = "dsh"
    base_url: str = ""
    api_token: str = ""
    agent_preset: str = ""
    default_model: str = ""
    first_token_timeout_sec: int = 600
    stall_timeout_sec: int = 300
    max_concurrent: int = 4
    skills: list[str] = field(default_factory=list)
    prompt_template_id: Optional[int] = None
    prompt_template_name: Optional[str] = None
    system_prompt: str = ""
    extra_config: dict[str, Any] = field(default_factory=dict)
    # Traceability of which config layers contributed to this resolved result
    resolved_from: list[dict[str, Any]] = field(default_factory=list)


def _find_config_row(
    session: Session,
    *,
    project_id: Optional[int],
    module_key: str,
) -> Optional[AgentConfig]:
    if project_id is None:
        stmt = select(AgentConfig).where(
            AgentConfig.project_id.is_(None),  # type: ignore[union-attr]
            AgentConfig.module_key == module_key,
            AgentConfig.is_enabled == True,  # noqa: E712
        )
    else:
        stmt = select(AgentConfig).where(
            AgentConfig.project_id == int(project_id),
            AgentConfig.module_key == module_key,
            AgentConfig.is_enabled == True,  # noqa: E712
        )
    return session.exec(stmt).first()


def _apply_layer(
    target: EffectiveAgentConfig,
    row: AgentConfig,
    *,
    layer_label: str,
) -> None:
    if (row.runtime_type or "").strip():
        target.runtime_type = row.runtime_type.strip()
    if (row.base_url or "").strip():
        target.base_url = row.base_url.strip().rstrip("/")
    if (row.api_token or "").strip():
        target.api_token = row.api_token.strip()
    if (row.agent_preset or "").strip():
        target.agent_preset = row.agent_preset.strip()
    if (row.default_model or "").strip():
        target.default_model = row.default_model.strip()
    if row.first_token_timeout_sec is not None and row.first_token_timeout_sec > 0:
        target.first_token_timeout_sec = int(row.first_token_timeout_sec)
    if row.stall_timeout_sec is not None and row.stall_timeout_sec > 0:
        target.stall_timeout_sec = int(row.stall_timeout_sec)
    if row.max_concurrent is not None and row.max_concurrent > 0:
        target.max_concurrent = int(row.max_concurrent)

    skills = parse_skills_json(row.skills_json)
    if skills:
        target.skills = skills
    if row.prompt_template_id is not None:
        target.prompt_template_id = int(row.prompt_template_id)
    if (row.system_prompt or "").strip():
        target.system_prompt = row.system_prompt.strip()

    extra = parse_extra_config_json(row.extra_config_json)
    if extra:
        target.extra_config.update(extra)

    target.resolved_from.append(
        {
            "id": row.id,
            "name": row.name,
            "scope": layer_label,
            "project_id": row.project_id,
            "module_key": row.module_key,
        }
    )


def resolve_agent_config(
    session: Session,
    *,
    project_id: Optional[int] = None,
    module_key: str = "global",
) -> EffectiveAgentConfig:
    """Resolve effective Agent config using 4-level inheritance + env fallback.

    Precedence (lowest -> highest):
    0. Environment variables (config.py)
    1. System global default (project_id=None, module_key="global")
    2. System module config (project_id=None, module_key=module_key)
    3. Project default global (project_id=P, module_key="global")
    4. Project module config (project_id=P, module_key=module_key)
    """
    clean_module = (module_key or "global").strip() or "global"
    eff = EffectiveAgentConfig(
        project_id=int(project_id) if project_id is not None else None,
        module_key=clean_module,
        runtime_type="dsh",
        base_url=(getattr(config, "DSH_BASE_URL", "") or "").strip().rstrip("/"),
        api_token=(getattr(config, "DSH_API_TOKEN", "") or "").strip(),
        agent_preset=(getattr(config, "AGENT_PRESET", "") or "").strip(),
        default_model="",
        first_token_timeout_sec=int(getattr(config, "AGENT_FIRST_TOKEN_TIMEOUT_SEC", 600)),
        stall_timeout_sec=int(getattr(config, "AGENT_STALL_TIMEOUT_SEC", 300)),
        max_concurrent=int(getattr(config, "AGENT_MAX_CONCURRENT", 4)),
    )

    # Layer 1: system global default
    sys_global = _find_config_row(session, project_id=None, module_key="global")
    if sys_global is not None:
        _apply_layer(eff, sys_global, layer_label="system_global")

    # Layer 2: system module override
    if clean_module != "global":
        sys_mod = _find_config_row(session, project_id=None, module_key=clean_module)
        if sys_mod is not None:
            _apply_layer(eff, sys_mod, layer_label="system_module")

    # Layer 3 & 4: project default global -> project module override
    if project_id is not None:
        proj_global = _find_config_row(session, project_id=int(project_id), module_key="global")
        if proj_global is not None:
            _apply_layer(eff, proj_global, layer_label="project_global")
        if clean_module != "global":
            proj_mod = _find_config_row(session, project_id=int(project_id), module_key=clean_module)
            if proj_mod is not None:
                _apply_layer(eff, proj_mod, layer_label="project_module")

    if eff.prompt_template_id is not None:
        tpl = agent_prompt(session, eff.prompt_template_id)
        if tpl is not None:
            eff.prompt_template_name = tpl.name
        else:
            eff.prompt_template_id = None

    return eff


def build_agent_instruction_prefix(
    session: Session,
    effective: EffectiveAgentConfig,
    *,
    override_skill: Optional[str] = None,
) -> str:
    """Compose the prompt prefix from bound PromptTemplate, system_prompt, and skills."""
    parts: list[str] = []

    # 1. Bound PromptTemplate content
    if effective.prompt_template_id is not None:
        tpl = agent_prompt(session, effective.prompt_template_id)
        if tpl is not None and (tpl.content or "").strip():
            parts.append(f"[Agent 提示词模板 · {tpl.name}]\n{tpl.content.strip()}")

    # 2. Agent-specific system prompt
    if (effective.system_prompt or "").strip():
        parts.append(f"[Agent 系统指令]\n{effective.system_prompt.strip()}")

    # 3. Skills: explicit per-turn override takes precedence; otherwise apply configured skills
    clean_override = (override_skill or "").strip()
    if clean_override:
        prefix = skill_prompt_prefix(clean_override)
        if prefix:
            parts.append(prefix.strip())
    elif effective.skills:
        skill_lines: list[str] = []
        for name in effective.skills:
            info = find_skill(name)
            if info is not None:
                skill_lines.append(f"- {info.name}：{info.description}")
            else:
                skill_lines.append(f"- {name}")
        if skill_lines:
            parts.append("本次对话请结合以下默认技能规范开展工作：\n" + "\n".join(skill_lines))

    if not parts:
        return ""
    return "\n\n".join(parts) + "\n\n"
