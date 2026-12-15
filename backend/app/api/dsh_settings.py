"""Administrator-only runtime configuration endpoints for DSH connection and Agent chat."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session

from app.db import get_session
from app.schemas.dsh_settings import (
    DshConnectionTestOut,
    DshConnectionTestRequest,
    DshSettingsOut,
    DshSettingsUpdate,
)
from app.services import agent_gateway
from app.services.dsh_settings import (
    build_settings_payload,
    reset_dsh_settings,
    resolve_probe_target,
    save_dsh_settings,
)
from app.services.permissions import require_admin

router = APIRouter(prefix="/api/dsh-settings", tags=["dsh-settings"])


@router.get("", response_model=DshSettingsOut)
def get_dsh_settings(
    request: Request,
    session: Session = Depends(get_session),
) -> DshSettingsOut:
    require_admin(request)
    return DshSettingsOut(**build_settings_payload(session))


@router.put("", response_model=DshSettingsOut)
def update_dsh_settings(
    body: DshSettingsUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> DshSettingsOut:
    require_admin(request)
    try:
        payload = save_dsh_settings(
            session,
            dsh_base_url=body.dsh_base_url,
            dsh_api_token=body.dsh_api_token,
            clear_dsh_api_token=body.clear_dsh_api_token,
            agent_enabled=body.agent_enabled,
            agent_preset=body.agent_preset,
            agent_first_token_timeout_sec=body.agent_first_token_timeout_sec,
            agent_stall_timeout_sec=body.agent_stall_timeout_sec,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return DshSettingsOut(**payload)


@router.post("/reset", response_model=DshSettingsOut)
def reset_dsh_settings_endpoint(
    request: Request,
    session: Session = Depends(get_session),
) -> DshSettingsOut:
    require_admin(request)
    return DshSettingsOut(**reset_dsh_settings(session))


@router.post("/test", response_model=DshConnectionTestOut)
def test_dsh_connection(
    request: Request,
    body: DshConnectionTestRequest | None = None,
    session: Session = Depends(get_session),
) -> DshConnectionTestOut:
    require_admin(request)
    req = body or DshConnectionTestRequest()
    try:
        target_url, target_token = resolve_probe_target(
            session,
            dsh_base_url=req.dsh_base_url,
            dsh_api_token=req.dsh_api_token,
            clear_dsh_api_token=req.clear_dsh_api_token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = agent_gateway.probe_connection(target_url, target_token)
    return DshConnectionTestOut(**result)
