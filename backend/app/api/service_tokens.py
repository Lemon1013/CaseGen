"""Project-scoped service account token management API (admin-only)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session, col, select

from app.db import get_session
from app.models.entities import Project, ServiceToken
from app.schemas.service_tokens import (
    ServiceTokenCreate,
    ServiceTokenCreateOut,
    ServiceTokenOut,
)
from app.services.permissions import current_user, require_admin
from app.services.service_tokens import generate_service_token, parse_scopes

router = APIRouter(
    prefix="/api/projects/{project_id}/service-tokens",
    tags=["service-tokens"],
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_out(row: ServiceToken) -> ServiceTokenOut:
    return ServiceTokenOut(
        id=int(row.id or 0),
        project_id=int(row.project_id),
        name=row.name,
        token_prefix=row.token_prefix,
        scopes=parse_scopes(row.scopes_json),
        is_active=bool(row.is_active),
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _require_project(session: Session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.get("", response_model=List[ServiceTokenOut])
def list_service_tokens(
    project_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> list[ServiceTokenOut]:
    require_admin(request)
    _require_project(session, project_id)
    rows = list(
        session.exec(
            select(ServiceToken)
            .where(ServiceToken.project_id == project_id)
            .order_by(col(ServiceToken.id).desc())
        ).all()
    )
    return [_to_out(r) for r in rows]


@router.post("", response_model=ServiceTokenCreateOut, status_code=status.HTTP_201_CREATED)
def create_service_token(
    project_id: int,
    body: ServiceTokenCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> ServiceTokenCreateOut:
    require_admin(request)
    project = _require_project(session, project_id)
    if project.status != "active":
        raise HTTPException(status_code=422, detail="Project is inactive")
    actor = current_user(request)
    created_by = int(actor.id) if actor is not None and getattr(actor, "id", 0) > 0 else None
    row, raw_token = generate_service_token(
        session,
        project_id=project_id,
        name=body.name,
        scopes=body.scopes,
        expires_in_days=body.expires_in_days,
        created_by=created_by,
    )
    base = _to_out(row)
    return ServiceTokenCreateOut(**base.model_dump(), token=raw_token)


@router.post("/{token_id}/revoke", response_model=ServiceTokenOut)
def revoke_service_token(
    project_id: int,
    token_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ServiceTokenOut:
    require_admin(request)
    row = session.get(ServiceToken, token_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(status_code=404, detail="Service token not found")
    if row.is_active:
        row.is_active = False
        row.updated_at = _utcnow()
        session.add(row)
        session.commit()
        session.refresh(row)
    return _to_out(row)


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_service_token(
    project_id: int,
    token_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> None:
    require_admin(request)
    row = session.get(ServiceToken, token_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(status_code=404, detail="Service token not found")
    session.delete(row)
    session.commit()
