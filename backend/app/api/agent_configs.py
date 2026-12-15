"""REST API for multi-project, multi-module Agent Config management (/api/agent-configs)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlmodel import Session, col, select

from app import config
from app.db import get_session
from app.models.agent_config import AgentConfig
from app.models.dshhub import DshHubSpace
from app.models.entities import Project, PromptTemplate
from app.schemas.agent_configs import (
    AgentConfigCreate,
    AgentConfigMetaOut,
    AgentConfigOut,
    AgentConfigTestOut,
    AgentConfigUpdate,
    AgentEnvDefaultsOut,
    AgentModuleMeta,
    AgentRuntimeInspectIn,
    AgentRuntimeInspectOut,
    AgentSkillMeta,
    EffectiveAgentConfigOut,
)
from app.services import agent_gateway
from app.services.agent_config import (
    BUILTIN_AGENT_MODULES,
    BUILTIN_MODULE_LABELS,
    agent_prompt,
    parse_extra_config_json,
    parse_skills_json,
    resolve_agent_config,
)
from app.services.agent_skills import list_skills
from app.services.dsh_webapi_client import (
    DshWebApiClient,
    DshWebApiError,
    normalize_model_ref,
)
from app.services.permissions import require_admin

router = APIRouter(prefix="/api/agent-configs", tags=["agent-configs"])

_MODULE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalize_module_key(raw: str) -> str:
    key = (raw or "").strip().lower()
    if not _MODULE_KEY_RE.match(key):
        raise HTTPException(
            status_code=422,
            detail="module_key 必须以小写字母开头，仅包含小写字母、数字、下划线或连字符",
        )
    return key


def _clean_skills(skills: list[str] | None) -> list[str]:
    if not skills:
        return []
    return list(dict.fromkeys(str(item).strip() for item in skills if str(item).strip()))


def _to_out(
    session: Session,
    row: AgentConfig,
    *,
    project_map: dict[int, str] | None = None,
    prompt_map: dict[int, str] | None = None,
) -> AgentConfigOut:
    proj_name: Optional[str] = None
    if row.project_id is not None:
        if project_map is not None:
            proj_name = project_map.get(row.project_id)
        else:
            p = session.get(Project, row.project_id)
            proj_name = p.name if p is not None else None

    tpl_name: Optional[str] = None
    if row.prompt_template_id is not None:
        if prompt_map is not None:
            tpl_name = prompt_map.get(row.prompt_template_id)
        else:
            tpl = agent_prompt(session, row.prompt_template_id)
            tpl_name = tpl.name if tpl is not None else None

    space_slug: Optional[str] = None
    if row.dshhub_space_id is not None:
        sp = session.get(DshHubSpace, row.dshhub_space_id)
        space_slug = (sp.slug or sp.name) if sp is not None else None

    return AgentConfigOut(
        id=int(row.id or 0),
        name=row.name,
        project_id=row.project_id,
        project_name=proj_name,
        module_key=row.module_key,
        module_label=BUILTIN_MODULE_LABELS.get(row.module_key, row.module_key),
        runtime_type=row.runtime_type or "dsh",
        is_enabled=bool(row.is_enabled),
        base_url=row.base_url or "",
        has_api_token=bool((row.api_token or "").strip()),
        agent_preset=row.agent_preset or "",
        default_model=row.default_model or "",
        first_token_timeout_sec=row.first_token_timeout_sec,
        stall_timeout_sec=row.stall_timeout_sec,
        max_concurrent=row.max_concurrent,
        skills=parse_skills_json(row.skills_json),
        prompt_template_id=row.prompt_template_id if tpl_name is not None else None,
        prompt_template_name=tpl_name,
        system_prompt=row.system_prompt or "",
        extra_config=parse_extra_config_json(row.extra_config_json),
        dshhub_space_id=row.dshhub_space_id,
        dshhub_space_slug=space_slug,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/meta", response_model=AgentConfigMetaOut)
def get_agent_config_meta(request: Request) -> AgentConfigMetaOut:
    require_admin(request)
    skills = [
        AgentSkillMeta(name=s.name, description=s.description, path=s.path)
        for s in list_skills()
    ]
    return AgentConfigMetaOut(
        modules=[AgentModuleMeta(**m) for m in BUILTIN_AGENT_MODULES],
        skills=skills,
        env_defaults=AgentEnvDefaultsOut(
            agent_enabled=bool(config.AGENT_ENABLED),
            dsh_base_url=str(config.DSH_BASE_URL or ""),
            has_dsh_api_token=bool((config.DSH_API_TOKEN or "").strip()),
            agent_preset=str(config.AGENT_PRESET or ""),
            first_token_timeout_sec=int(config.AGENT_FIRST_TOKEN_TIMEOUT_SEC),
            stall_timeout_sec=int(config.AGENT_STALL_TIMEOUT_SEC),
            max_concurrent=int(config.AGENT_MAX_CONCURRENT),
            skills_dir=str(config.AGENT_SKILLS_DIR or ".agents/skills"),
        ),
    )


@router.get("/effective", response_model=EffectiveAgentConfigOut)
def get_effective_agent_config(
    request: Request,
    project_id: Optional[int] = Query(default=None, ge=1),
    module_key: str = Query(default="global", min_length=1, max_length=64),
    session: Session = Depends(get_session),
) -> EffectiveAgentConfigOut:
    require_admin(request)
    clean_mod = _normalize_module_key(module_key)
    eff = resolve_agent_config(session, project_id=project_id, module_key=clean_mod)
    return EffectiveAgentConfigOut(
        project_id=eff.project_id,
        module_key=eff.module_key,
        module_label=BUILTIN_MODULE_LABELS.get(eff.module_key, eff.module_key),
        runtime_type=eff.runtime_type,
        base_url=eff.base_url,
        has_api_token=bool(eff.api_token),
        agent_preset=eff.agent_preset,
        default_model=eff.default_model,
        first_token_timeout_sec=eff.first_token_timeout_sec,
        stall_timeout_sec=eff.stall_timeout_sec,
        max_concurrent=eff.max_concurrent,
        skills=eff.skills,
        prompt_template_id=eff.prompt_template_id,
        prompt_template_name=eff.prompt_template_name,
        system_prompt=eff.system_prompt,
        extra_config=eff.extra_config,
        resolved_from=eff.resolved_from,
    )


@router.get("", response_model=List[AgentConfigOut])
def list_agent_configs(
    request: Request,
    scope: Literal["all", "global", "project"] = Query(default="all"),
    project_id: Optional[int] = Query(default=None, ge=1),
    module_key: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
) -> list[AgentConfigOut]:
    require_admin(request)
    stmt = select(AgentConfig)
    if scope == "global":
        stmt = stmt.where(AgentConfig.project_id.is_(None))  # type: ignore[union-attr]
    elif scope == "project":
        if project_id is not None:
            stmt = stmt.where(AgentConfig.project_id == project_id)
        else:
            stmt = stmt.where(AgentConfig.project_id.is_not(None))  # type: ignore[union-attr]
    elif project_id is not None:
        stmt = stmt.where(AgentConfig.project_id == project_id)

    if module_key:
        stmt = stmt.where(AgentConfig.module_key == module_key.strip().lower())

    rows = list(
        session.exec(
            stmt.order_by(col(AgentConfig.project_id).asc(), col(AgentConfig.id).asc())
        ).all()
    )
    if not rows:
        return []

    pids = list({r.project_id for r in rows if r.project_id is not None})
    project_map = (
        {
            int(p.id): p.name
            for p in session.exec(select(Project).where(col(Project.id).in_(pids))).all()
            if p.id is not None
        }
        if pids
        else {}
    )
    tids = list({r.prompt_template_id for r in rows if r.prompt_template_id is not None})
    prompt_map = (
        {
            int(t.id): t.name
            for t in session.exec(select(PromptTemplate).where(col(PromptTemplate.id).in_(tids))).all()
            if t.id is not None and t.visibility in {"system", "shared"}
        }
        if tids
        else {}
    )
    return [_to_out(session, r, project_map=project_map, prompt_map=prompt_map) for r in rows]


@router.post("", response_model=AgentConfigOut, status_code=status.HTTP_201_CREATED)
def create_agent_config(
    body: AgentConfigCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> AgentConfigOut:
    require_admin(request)
    module_key = _normalize_module_key(body.module_key)

    if body.project_id is not None:
        if session.get(Project, body.project_id) is None:
            raise HTTPException(status_code=404, detail="Project not found")
    if body.prompt_template_id is not None:
        if agent_prompt(session, body.prompt_template_id) is None:
            raise HTTPException(status_code=404, detail="Prompt template not found")

    # Uniqueness check on (project_id, module_key)
    dup_stmt = select(AgentConfig).where(AgentConfig.module_key == module_key)
    if body.project_id is None:
        dup_stmt = dup_stmt.where(AgentConfig.project_id.is_(None))  # type: ignore[union-attr]
    else:
        dup_stmt = dup_stmt.where(AgentConfig.project_id == body.project_id)
    if session.exec(dup_stmt).first() is not None:
        raise HTTPException(
            status_code=409,
            detail=f"该作用域下已存在模块「{module_key}」的 Agent 配置，请直接编辑现有配置",
        )

    now = _utcnow()
    row = AgentConfig(
        name=body.name.strip(),
        project_id=body.project_id,
        module_key=module_key,
        runtime_type=body.runtime_type.strip().lower() or "dsh",
        is_enabled=bool(body.is_enabled),
        base_url=body.base_url.strip().rstrip("/"),
        api_token=body.api_token.strip(),
        agent_preset=body.agent_preset.strip(),
        default_model=body.default_model.strip(),
        first_token_timeout_sec=body.first_token_timeout_sec,
        stall_timeout_sec=body.stall_timeout_sec,
        max_concurrent=body.max_concurrent,
        skills_json=json.dumps(_clean_skills(body.skills), ensure_ascii=False),
        prompt_template_id=body.prompt_template_id,
        system_prompt=body.system_prompt,
        extra_config_json=json.dumps(body.extra_config or {}, ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _to_out(session, row)


@router.put("/{config_id}", response_model=AgentConfigOut)
def update_agent_config(
    config_id: int,
    body: AgentConfigUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> AgentConfigOut:
    require_admin(request)
    row = session.get(AgentConfig, config_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Agent config not found")

    fields = body.model_fields_set
    if "prompt_template_id" in fields and body.prompt_template_id is not None:
        if agent_prompt(session, body.prompt_template_id) is None:
            raise HTTPException(status_code=404, detail="Prompt template not found")

    if "name" in fields and body.name is not None:
        row.name = body.name.strip()
    if "runtime_type" in fields and body.runtime_type is not None:
        row.runtime_type = body.runtime_type.strip().lower() or "dsh"
    if "is_enabled" in fields and body.is_enabled is not None:
        row.is_enabled = bool(body.is_enabled)
    if "base_url" in fields and body.base_url is not None:
        row.base_url = body.base_url.strip().rstrip("/")
    if body.clear_api_token:
        row.api_token = ""
    elif "api_token" in fields and body.api_token is not None and body.api_token.strip():
        row.api_token = body.api_token.strip()
    if "agent_preset" in fields and body.agent_preset is not None:
        row.agent_preset = body.agent_preset.strip()
    if "default_model" in fields and body.default_model is not None:
        row.default_model = body.default_model.strip()
    if "first_token_timeout_sec" in fields:
        row.first_token_timeout_sec = body.first_token_timeout_sec
    if "stall_timeout_sec" in fields:
        row.stall_timeout_sec = body.stall_timeout_sec
    if "max_concurrent" in fields:
        row.max_concurrent = body.max_concurrent
    if "skills" in fields and body.skills is not None:
        row.skills_json = json.dumps(_clean_skills(body.skills), ensure_ascii=False)
    if "prompt_template_id" in fields:
        row.prompt_template_id = body.prompt_template_id
    if "system_prompt" in fields and body.system_prompt is not None:
        row.system_prompt = body.system_prompt
    if "extra_config" in fields and body.extra_config is not None:
        row.extra_config_json = json.dumps(body.extra_config, ensure_ascii=False)

    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _to_out(session, row)


@router.delete("/{config_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_agent_config(
    config_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    require_admin(request)
    row = session.get(AgentConfig, config_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Agent config not found")
    session.delete(row)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{config_id}/test", response_model=AgentConfigTestOut)
def test_agent_config(
    config_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> AgentConfigTestOut:
    require_admin(request)
    row = session.get(AgentConfig, config_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Agent config not found")

    # Resolve effective connection params (so a config inheriting base_url/token from parent still tests cleanly)
    eff = resolve_agent_config(session, project_id=row.project_id, module_key=row.module_key)
    target_url = (row.base_url or "").strip().rstrip("/") or eff.base_url
    target_token = (row.api_token or "").strip() or eff.api_token
    ok, msg = agent_gateway.test_connection(base_url=target_url, api_token=target_token)
    return AgentConfigTestOut(ok=ok, message=msg)


@router.post("/inspect-runtime", response_model=AgentRuntimeInspectOut)
def inspect_agent_runtime(
    body: AgentRuntimeInspectIn,
    request: Request,
    session: Session = Depends(get_session),
) -> AgentRuntimeInspectOut:
    """Fetch live models, providers, presets & system status from the target DSH Web API."""
    require_admin(request)
    target_url = (body.base_url or "").strip().rstrip("/")
    target_token = (body.api_token or "").strip()

    if body.config_id is not None:
        row = session.get(AgentConfig, body.config_id)
        if row is not None:
            eff = resolve_agent_config(session, project_id=row.project_id, module_key=row.module_key)
            target_url = target_url or (row.base_url or "").strip().rstrip("/") or eff.base_url
            target_token = target_token or (row.api_token or "").strip() or eff.api_token
    else:
        eff = resolve_agent_config(
            session, project_id=body.project_id, module_key=body.module_key or "global"
        )
        target_url = target_url or eff.base_url
        target_token = target_token or eff.api_token

    if not target_url:
        raise HTTPException(status_code=422, detail="未解析到有效的 DSH API Base URL")

    web_client = DshWebApiClient(base_url=target_url, api_token=target_token)
    try:
        models_data = web_client.list_models()
    except DshWebApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    raw_default = models_data.get("defaultModel")
    if isinstance(raw_default, dict):
        default_model = normalize_model_ref(
            str(raw_default.get("provider") or ""),
            str(raw_default.get("model") or raw_default.get("id") or ""),
        )
    else:
        default_model = str(raw_default or "").strip()

    normalized_models: list[dict[str, object]] = []
    for m in models_data.get("models") or []:
        if not isinstance(m, dict):
            continue
        prov = str(m.get("provider") or "").strip()
        mid = str(m.get("id") or m.get("model") or "").strip()
        if not mid:
            continue
        normalized_models.append(
            {
                "provider": prov,
                "id": mid,
                "name": str(m.get("name") or mid),
                "model_ref": normalize_model_ref(prov, mid),
            }
        )

    try:
        sys_status = web_client.get_system_status()
    except DshWebApiError:
        sys_status = {}
    try:
        providers = web_client.list_providers()
    except DshWebApiError:
        providers = []
    try:
        presets = web_client.list_presets()
    except DshWebApiError:
        presets = []

    return AgentRuntimeInspectOut(
        base_url=target_url,
        system_status=sys_status,
        default_model=default_model,
        models=normalized_models,
        providers=providers,
        presets=presets,
    )
