"""REST API for DshHub dynamic Agent space provisioning and AgentConfig binding (/api/dshhub)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlmodel import Session, col, select

from app.db import get_session
from app.models.agent_config import AgentConfig
from app.models.dshhub import DshHubSettings, DshHubSpace
from app.models.entities import ModelConfig, Project
from app.schemas.dshhub import (
    DshHubKeyCreatedOut,
    DshHubKeyCreateIn,
    DshHubKeyOut,
    DshHubSetDefaultModelIn,
    DshHubSetDefaultModelOut,
    DshHubSettingsOut,
    DshHubSettingsUpdate,
    DshHubSpaceBindIn,
    DshHubSpaceBindingOut,
    DshHubSpaceBindOut,
    DshHubSpaceCreate,
    DshHubSpaceModelsOut,
    DshHubSpaceOut,
    DshHubTestOut,
    DshWebModelItem,
    DshWebPresetItem,
    DshWebProviderItem,
)
from app.services.agent_config import BUILTIN_MODULE_LABELS
from app.services.dsh_webapi_client import (
    DshWebApiClient,
    DshWebApiError,
    normalize_model_ref,
)
from app.services.dshhub_client import (
    DshHubClient,
    DshHubError,
    build_dshhub_model_from_casegen,
)
from app.services.permissions import require_admin

router = APIRouter(prefix="/api/dshhub", tags=["dshhub"])

_MODULE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _get_or_init_settings(session: Session) -> DshHubSettings:
    row = session.get(DshHubSettings, 1)
    if row is None:
        now = _utcnow()
        row = DshHubSettings(id=1, created_at=now, updated_at=now)
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def _settings_out(row: DshHubSettings) -> DshHubSettingsOut:
    return DshHubSettingsOut(
        console_url=row.console_url or "",
        has_management_token=bool((row.management_token or "").strip()),
        management_token_prefix=row.management_token_prefix or "",
        default_image=row.default_image or "",
        default_limits=_json_dict(row.default_limits_json),
        updated_at=row.updated_at,
    )


def _make_client(session: Session) -> DshHubClient:
    cfg = _get_or_init_settings(session)
    return DshHubClient(
        console_url=cfg.console_url,
        management_token=cfg.management_token,
    )


def _endpoint_url(base_url: str, api_prefix: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    prefix = (api_prefix or "/api/v1").strip()
    if not base:
        return ""
    if not prefix.startswith("/"):
        prefix = "/" + prefix
    return base + prefix


def _space_bindings(session: Session, space_ids: list[int]) -> dict[int, list[DshHubSpaceBindingOut]]:
    if not space_ids:
        return {}
    rows = list(
        session.exec(
            select(AgentConfig).where(col(AgentConfig.dshhub_space_id).in_(space_ids))
        ).all()
    )
    pids = list({r.project_id for r in rows if r.project_id is not None})
    pmap = (
        {
            int(p.id): p.name
            for p in session.exec(select(Project).where(col(Project.id).in_(pids))).all()
            if p.id is not None
        }
        if pids
        else {}
    )
    out: dict[int, list[DshHubSpaceBindingOut]] = {}
    for r in rows:
        if r.dshhub_space_id is None:
            continue
        out.setdefault(int(r.dshhub_space_id), []).append(
            DshHubSpaceBindingOut(
                agent_config_id=int(r.id or 0),
                name=r.name,
                project_id=r.project_id,
                project_name=pmap.get(r.project_id) if r.project_id is not None else None,
                module_key=r.module_key,
            )
        )
    return out


def _space_out(
    session: Session,
    row: DshHubSpace,
    *,
    bindings_map: dict[int, list[DshHubSpaceBindingOut]] | None = None,
) -> DshHubSpaceOut:
    sid = int(row.id or 0)
    bmap = bindings_map if bindings_map is not None else _space_bindings(session, [sid])
    return DshHubSpaceOut(
        id=sid,
        remote_space_id=row.remote_space_id,
        name=row.name,
        slug=row.slug,
        status=row.status,
        base_url=row.base_url,
        api_prefix=row.api_prefix or "/api/v1",
        endpoint_url=_endpoint_url(row.base_url, row.api_prefix),
        has_data_token=bool((row.data_token or "").strip()),
        data_token_prefix=row.data_token_prefix or "",
        model_source=row.model_source or "",
        model_summary=_json_dict(row.model_summary_json),
        model_key_hint=row.model_key_hint or "",
        image=row.image or "",
        limits=_json_dict(row.limits_json),
        instance_status=row.instance_status or "",
        last_error=row.last_error,
        attempts=int(row.attempts or 0),
        poll_after_ms=int(row.poll_after_ms or 0),
        bindings=bmap.get(sid, []),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _apply_remote_space_fields(
    row: DshHubSpace,
    space_data: dict[str, Any],
    instance_data: Optional[dict[str, Any]] = None,
) -> None:
    if space_data.get("name"):
        row.name = str(space_data["name"])
    if space_data.get("slug"):
        row.slug = str(space_data["slug"])
    if space_data.get("status"):
        row.status = str(space_data["status"])
    if space_data.get("base_url"):
        row.base_url = str(space_data["base_url"]).rstrip("/")
    if space_data.get("api_prefix"):
        row.api_prefix = str(space_data["api_prefix"])
    if space_data.get("model_source") is not None:
        row.model_source = str(space_data.get("model_source") or "")
    if isinstance(space_data.get("model"), dict):
        row.model_summary_json = json.dumps(space_data["model"], ensure_ascii=False)
    if space_data.get("model_key_hint") is not None:
        row.model_key_hint = str(space_data.get("model_key_hint") or "")
    if "last_error" in space_data:
        row.last_error = str(space_data["last_error"]) if space_data["last_error"] else None
    if space_data.get("attempts") is not None:
        row.attempts = int(space_data["attempts"] or 0)
    if space_data.get("poll_after_ms") is not None:
        row.poll_after_ms = int(space_data["poll_after_ms"] or 0)
    elif row.status in {"ready", "failed"}:
        row.poll_after_ms = 0

    if isinstance(instance_data, dict):
        if instance_data.get("status"):
            row.instance_status = str(instance_data["status"])
        if instance_data.get("image"):
            row.image = str(instance_data["image"])
    row.updated_at = _utcnow()


def _bind_space_to_agent_config(
    session: Session,
    *,
    space: DshHubSpace,
    project_id: Optional[int],
    module_key: str,
    config_name: Optional[str] = None,
) -> AgentConfig:
    clean_mod = (module_key or "global").strip().lower()
    if not _MODULE_KEY_RE.match(clean_mod):
        raise HTTPException(status_code=422, detail="无效的 module_key")
    if project_id is not None and session.get(Project, project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    endpoint = _endpoint_url(space.base_url, space.api_prefix)
    if not endpoint:
        raise HTTPException(status_code=422, detail="该服务空间尚未返回有效的 base_url")
    if not (space.data_token or "").strip():
        raise HTTPException(
            status_code=422,
            detail="CaseGen 本地未保存该空间的 dshk_ 数据令牌，请先在「令牌管理」中追加一把新令牌并设为默认",
        )

    stmt = select(AgentConfig).where(AgentConfig.module_key == clean_mod)
    if project_id is None:
        stmt = stmt.where(AgentConfig.project_id.is_(None))  # type: ignore[union-attr]
    else:
        stmt = stmt.where(AgentConfig.project_id == project_id)
    existing = session.exec(stmt).first()

    now = _utcnow()
    if existing is not None:
        existing.runtime_type = "dsh"
        existing.base_url = endpoint
        existing.api_token = space.data_token.strip()
        existing.dshhub_space_id = space.id
        existing.is_enabled = True
        if config_name and config_name.strip():
            existing.name = config_name.strip()
        existing.updated_at = now
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing

    mod_label = BUILTIN_MODULE_LABELS.get(clean_mod, clean_mod)
    scope_prefix = "系统全局"
    if project_id is not None:
        proj = session.get(Project, project_id)
        scope_prefix = f"项目·{proj.name}" if proj else f"项目#{project_id}"
    row = AgentConfig(
        name=(config_name or "").strip() or f"{scope_prefix} · {mod_label}",
        project_id=project_id,
        module_key=clean_mod,
        runtime_type="dsh",
        is_enabled=True,
        base_url=endpoint,
        api_token=space.data_token.strip(),
        dshhub_space_id=space.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@router.get("/settings", response_model=DshHubSettingsOut)
def get_dshhub_settings(
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSettingsOut:
    require_admin(request)
    return _settings_out(_get_or_init_settings(session))


@router.put("/settings", response_model=DshHubSettingsOut)
def update_dshhub_settings(
    body: DshHubSettingsUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSettingsOut:
    require_admin(request)
    row = _get_or_init_settings(session)
    fields = body.model_fields_set
    if "console_url" in fields and body.console_url is not None:
        row.console_url = body.console_url.strip().rstrip("/")
    if body.clear_management_token:
        row.management_token = ""
        row.management_token_prefix = ""
    elif "management_token" in fields and body.management_token is not None and body.management_token.strip():
        tok = body.management_token.strip()
        row.management_token = tok
        row.management_token_prefix = tok[:12]
    if "default_image" in fields and body.default_image is not None:
        row.default_image = body.default_image.strip()
    if "default_limits" in fields:
        row.default_limits_json = json.dumps(
            body.default_limits.model_dump(exclude_none=True) if body.default_limits else {},
            ensure_ascii=False,
        )
    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _settings_out(row)


@router.post("/settings/test", response_model=DshHubTestOut)
def test_dshhub_settings(
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubTestOut:
    require_admin(request)
    client = _make_client(session)
    ok, msg = client.test_connection()
    return DshHubTestOut(ok=ok, message=msg)


@router.get("/spaces", response_model=List[DshHubSpaceOut])
def list_dshhub_spaces(
    request: Request,
    sync: bool = Query(default=False),
    session: Session = Depends(get_session),
) -> list[DshHubSpaceOut]:
    require_admin(request)
    if sync:
        client = _make_client(session)
        try:
            remote_list = client.list_spaces()
        except DshHubError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

        existing_by_remote = {
            r.remote_space_id: r
            for r in session.exec(select(DshHubSpace)).all()
        }
        now = _utcnow()
        for item in remote_list:
            rid = str(item.get("id") or "").strip()
            if not rid:
                continue
            row = existing_by_remote.get(rid)
            if row is None:
                row = DshHubSpace(
                    remote_space_id=rid,
                    name=str(item.get("name") or item.get("slug") or rid),
                    slug=str(item.get("slug") or ""),
                    status=str(item.get("status") or "pending"),
                    base_url=str(item.get("base_url") or "").rstrip("/"),
                    api_prefix=str(item.get("api_prefix") or "/api/v1"),
                    created_at=now,
                    updated_at=now,
                )
            _apply_remote_space_fields(row, item)
            session.add(row)
        session.commit()

    rows = list(
        session.exec(select(DshHubSpace).order_by(col(DshHubSpace.id).desc())).all()
    )
    bmap = _space_bindings(session, [int(r.id) for r in rows if r.id is not None])
    return [_space_out(session, r, bindings_map=bmap) for r in rows]


@router.post("/spaces", response_model=DshHubSpaceOut, status_code=status.HTTP_202_ACCEPTED)
def create_dshhub_space(
    body: DshHubSpaceCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSpaceOut:
    require_admin(request)
    cfg = _get_or_init_settings(session)
    client = _make_client(session)

    payload: dict[str, Any] = {
        "name": body.name.strip(),
        "key_label": body.key_label.strip() or "casegen",
    }
    if body.slug and body.slug.strip():
        clean_slug = body.slug.strip().lower()
        if not _SLUG_RE.match(clean_slug):
            raise HTTPException(
                status_code=422,
                detail="slug 仅支持小写字母、数字和连字符，长度 1-32",
            )
        payload["slug"] = clean_slug

    image = (body.image or "").strip() or (cfg.default_image or "").strip()
    if image:
        payload["image"] = image

    limits_dict = (
        body.limits.model_dump(exclude_none=True)
        if body.limits is not None
        else _json_dict(cfg.default_limits_json)
    )
    if limits_dict:
        payload["limits"] = limits_dict

    if body.model_mode == "model_config":
        if not body.model_config_id:
            raise HTTPException(status_code=422, detail="请选择一个 CaseGen 模型配置")
        m_row = session.get(ModelConfig, body.model_config_id)
        if m_row is None:
            raise HTTPException(status_code=404, detail="所选模型配置不存在")
        if len((m_row.api_key or "").strip()) < 8:
            raise HTTPException(status_code=422, detail="所选模型配置的 API Key 长度不足 8 位，无法写入 DshHub")
        payload["model"] = build_dshhub_model_from_casegen(m_row)
    elif body.model_mode == "custom":
        if body.custom_model is None:
            raise HTTPException(status_code=422, detail="请填写自定义模型配置")
        payload["model"] = body.custom_model.model_dump(exclude_none=True)

    try:
        resp = client.create_space(payload)
    except DshHubError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    space_data = resp.get("space") if isinstance(resp.get("space"), dict) else {}
    remote_id = str(space_data.get("id") or "").strip()
    if not remote_id:
        raise HTTPException(status_code=502, detail="DshHub 未返回有效的 space.id")

    data_token = str(resp.get("token") or "").strip()
    token_prefix = str(resp.get("token_prefix") or (data_token[:12] if data_token else "")).strip()

    now = _utcnow()
    row = DshHubSpace(
        remote_space_id=remote_id,
        name=body.name.strip(),
        slug=str(space_data.get("slug") or body.slug or ""),
        status=str(space_data.get("status") or "pending"),
        base_url=str(space_data.get("base_url") or "").rstrip("/"),
        api_prefix=str(space_data.get("api_prefix") or "/api/v1"),
        data_token=data_token,
        data_token_prefix=token_prefix,
        image=image,
        limits_json=json.dumps(limits_dict, ensure_ascii=False),
        poll_after_ms=int(resp.get("poll_after_ms") or 2000),
        created_at=now,
        updated_at=now,
    )
    if "model" in payload and isinstance(payload["model"], dict):
        safe_model = {k: v for k, v in payload["model"].items() if k != "api_key"}
        row.model_summary_json = json.dumps(safe_model, ensure_ascii=False)
        row.model_source = "provided"
    else:
        row.model_source = "default"

    session.add(row)
    session.commit()
    session.refresh(row)

    if body.bind_module_key and body.bind_module_key.strip():
        _bind_space_to_agent_config(
            session,
            space=row,
            project_id=body.bind_project_id,
            module_key=body.bind_module_key,
        )

    return _space_out(session, row)


@router.get("/spaces/{space_id}/refresh", response_model=DshHubSpaceOut)
def refresh_dshhub_space(
    space_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSpaceOut:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    client = _make_client(session)
    try:
        resp = client.get_space(row.remote_space_id)
    except DshHubError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    space_data = resp.get("space") if isinstance(resp.get("space"), dict) else {}
    inst_data = resp.get("instance") if isinstance(resp.get("instance"), dict) else None
    _apply_remote_space_fields(row, space_data, inst_data)
    session.add(row)
    session.commit()
    session.refresh(row)
    return _space_out(session, row)


@router.post("/spaces/{space_id}/retry", response_model=DshHubSpaceOut)
def retry_dshhub_space(
    space_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSpaceOut:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    client = _make_client(session)
    try:
        resp = client.retry_space(row.remote_space_id)
    except DshHubError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    space_data = resp.get("space") if isinstance(resp.get("space"), dict) else {}
    row.status = str(space_data.get("status") or "pending")
    row.last_error = None
    row.poll_after_ms = int(resp.get("poll_after_ms") or 2000)
    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _space_out(session, row)


@router.delete("/spaces/{space_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dshhub_space(
    space_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    client = _make_client(session)
    try:
        client.delete_space(row.remote_space_id)
    except DshHubError as exc:
        if exc.status_code != 404:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    bound_configs = list(
        session.exec(select(AgentConfig).where(AgentConfig.dshhub_space_id == space_id)).all()
    )
    now = _utcnow()
    for cfg_row in bound_configs:
        cfg_row.dshhub_space_id = None
        cfg_row.base_url = ""
        cfg_row.api_token = ""
        cfg_row.updated_at = now
        session.add(cfg_row)

    session.delete(row)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/spaces/{space_id}/bind", response_model=DshHubSpaceBindOut)
def bind_dshhub_space(
    space_id: int,
    body: DshHubSpaceBindIn,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSpaceBindOut:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    bound = _bind_space_to_agent_config(
        session,
        space=row,
        project_id=body.project_id,
        module_key=body.module_key,
        config_name=body.config_name,
    )
    return DshHubSpaceBindOut(
        ok=True,
        message=f"已绑定到 Agent 配置「{bound.name}」（{_endpoint_url(row.base_url, row.api_prefix)}）",
        agent_config_id=int(bound.id or 0),
        space=_space_out(session, row),
    )


@router.get("/spaces/{space_id}/keys", response_model=List[DshHubKeyOut])
def list_dshhub_space_keys(
    space_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> list[DshHubKeyOut]:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    client = _make_client(session)
    try:
        keys = client.list_keys(row.remote_space_id)
    except DshHubError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return [
        DshHubKeyOut(
            id=str(k.get("id") or ""),
            label=str(k.get("label") or ""),
            prefix=str(k.get("prefix") or ""),
            created_at=str(k["created_at"]) if k.get("created_at") else None,
            last_used_at=str(k["last_used_at"]) if k.get("last_used_at") else None,
            revoked_at=str(k["revoked_at"]) if k.get("revoked_at") else None,
        )
        for k in keys
    ]


@router.post(
    "/spaces/{space_id}/keys",
    response_model=DshHubKeyCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
def create_dshhub_space_key(
    space_id: int,
    body: DshHubKeyCreateIn,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubKeyCreatedOut:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    client = _make_client(session)
    try:
        resp = client.create_key(row.remote_space_id, label=body.label)
    except DshHubError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    token = str(resp.get("token") or "").strip()
    prefix = str(resp.get("token_prefix") or (token[:12] if token else "")).strip()
    updated_bindings = 0

    if token and (body.set_as_default or not (row.data_token or "").strip()):
        row.data_token = token
        row.data_token_prefix = prefix
        row.updated_at = _utcnow()
        session.add(row)
        bound_configs = list(
            session.exec(select(AgentConfig).where(AgentConfig.dshhub_space_id == space_id)).all()
        )
        for cfg_row in bound_configs:
            cfg_row.api_token = token
            cfg_row.updated_at = _utcnow()
            session.add(cfg_row)
            updated_bindings += 1
        session.commit()

    return DshHubKeyCreatedOut(
        token=token,
        token_prefix=prefix,
        updated_bindings=updated_bindings,
    )


@router.delete(
    "/spaces/{space_id}/keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_dshhub_space_key(
    space_id: int,
    key_id: str,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    client = _make_client(session)
    try:
        client.revoke_key(row.remote_space_id, key_id)
    except DshHubError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# DSH Web API Data-Plane Model Inspection & Switching (REQ-DSH-WEBAPI-002)
# ---------------------------------------------------------------------------


def _make_space_webapi_client(row: DshHubSpace) -> tuple[str, DshWebApiClient]:
    endpoint = _endpoint_url(row.base_url, row.api_prefix)
    if not endpoint:
        raise HTTPException(status_code=422, detail="该服务空间尚未分配有效的数据面地址")
    token = (row.data_token or "").strip()
    if not token:
        raise HTTPException(
            status_code=422,
            detail="CaseGen 本地未保存该空间的 dshk_ 数据令牌，请先在「令牌管理」中追加并设为默认",
        )
    return endpoint, DshWebApiClient(base_url=endpoint, api_token=token)


def _normalize_models_payload(models_data: dict[str, Any]) -> tuple[str, list[DshWebModelItem]]:
    raw_default = models_data.get("defaultModel")
    default_str = ""
    if isinstance(raw_default, dict):
        default_str = normalize_model_ref(
            str(raw_default.get("provider") or ""),
            str(raw_default.get("model") or raw_default.get("id") or ""),
        )
    elif raw_default:
        default_str = str(raw_default).strip()

    items: list[DshWebModelItem] = []
    for m in models_data.get("models") or []:
        if not isinstance(m, dict):
            continue
        prov = str(m.get("provider") or "").strip()
        mid = str(m.get("id") or m.get("model") or "").strip()
        if not mid:
            continue
        mref = normalize_model_ref(prov, mid)
        is_def = bool(m.get("isDefault")) or (
            bool(default_str) and default_str in {mref, mid}
        )
        items.append(
            DshWebModelItem(
                provider=prov,
                id=mid,
                name=str(m.get("name") or mid),
                model_ref=mref,
                is_default=is_def,
            )
        )
    return default_str, items


@router.get("/spaces/{space_id}/models", response_model=DshHubSpaceModelsOut)
def get_dshhub_space_models(
    space_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSpaceModelsOut:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    endpoint, web_client = _make_space_webapi_client(row)

    try:
        models_data = web_client.list_models()
    except DshWebApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    default_str, model_items = _normalize_models_payload(models_data)

    try:
        sys_status = web_client.get_system_status()
    except DshWebApiError:
        sys_status = {}

    try:
        raw_providers = web_client.list_providers()
    except DshWebApiError:
        raw_providers = []
    providers = [
        DshWebProviderItem(
            id=str(p.get("id") or p.get("provider") or p.get("name") or ""),
            name=str(p.get("name") or p.get("id") or p.get("provider") or ""),
            raw=p,
        )
        for p in raw_providers
    ]

    try:
        raw_presets = web_client.list_presets()
    except DshWebApiError:
        raw_presets = []
    presets = [
        DshWebPresetItem(
            id=str(p.get("id") or p.get("name") or ""),
            name=str(p.get("name") or p.get("id") or ""),
            description=str(p.get("description") or ""),
        )
        for p in raw_presets
        if str(p.get("id") or p.get("name") or "").strip()
    ]

    return DshHubSpaceModelsOut(
        space_id=int(row.id or 0),
        endpoint_url=endpoint,
        system_status=sys_status,
        default_model=default_str,
        models=model_items,
        providers=providers,
        presets=presets,
    )


@router.put("/spaces/{space_id}/models/default", response_model=DshHubSetDefaultModelOut)
def set_dshhub_space_default_model(
    space_id: int,
    body: DshHubSetDefaultModelIn,
    request: Request,
    session: Session = Depends(get_session),
) -> DshHubSetDefaultModelOut:
    require_admin(request)
    row = session.get(DshHubSpace, space_id)
    if row is None:
        raise HTTPException(status_code=404, detail="DshHub space not found")
    _, web_client = _make_space_webapi_client(row)

    try:
        web_client.set_default_model(provider=body.provider, model=body.model)
    except DshWebApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    canonical = normalize_model_ref(body.provider or "", body.model)
    summary = _json_dict(row.model_summary_json)
    summary["model"] = body.model.strip()
    if body.provider and body.provider.strip():
        summary["provider"] = body.provider.strip()
    row.model_summary_json = json.dumps(summary, ensure_ascii=False)
    row.updated_at = _utcnow()
    session.add(row)

    updated_bindings = 0
    if body.sync_bound_configs:
        bound_configs = list(
            session.exec(select(AgentConfig).where(AgentConfig.dshhub_space_id == space_id)).all()
        )
        for cfg_row in bound_configs:
            cfg_row.default_model = canonical
            cfg_row.updated_at = _utcnow()
            session.add(cfg_row)
            updated_bindings += 1

    session.commit()
    return DshHubSetDefaultModelOut(
        ok=True,
        message=f"已将实例默认模型切换为 {canonical}"
        + (f"，并同步更新 {updated_bindings} 个已绑定的 Agent 配置" if updated_bindings else ""),
        default_model=canonical,
        updated_bindings=updated_bindings,
    )
