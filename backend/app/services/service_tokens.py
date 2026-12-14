"""Service account token issuance and verification for automated project integrations."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlmodel import Session, select

from app.models.entities import ServiceToken

SERVICE_TOKEN_PREFIX = "cg_sa_"


@dataclass(frozen=True, slots=True)
class ServiceTokenIdentity:
    id: int
    project_id: int
    name: str
    scopes: tuple[str, ...]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_service_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def parse_scopes(raw: str | None) -> list[str]:
    if not raw:
        return ["req_monitor"]
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return ["req_monitor"]
    if not isinstance(data, list):
        return ["req_monitor"]
    return [str(item) for item in data if item]


def generate_service_token(
    session: Session,
    *,
    project_id: int,
    name: str,
    scopes: list[str],
    expires_in_days: int | None = None,
    created_by: int | None = None,
) -> tuple[ServiceToken, str]:
    raw_secret = f"{SERVICE_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    now = _utcnow()
    expires_at = now + timedelta(days=expires_in_days) if expires_in_days else None
    row = ServiceToken(
        project_id=project_id,
        name=name.strip(),
        token_prefix=raw_secret[:14],
        token_hash=hash_service_token(raw_secret),
        scopes_json=json.dumps(scopes or ["req_monitor"], ensure_ascii=False),
        is_active=True,
        expires_at=expires_at,
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row, raw_secret


def verify_service_token(
    session: Session,
    raw_token: str | None,
) -> Optional[ServiceTokenIdentity]:
    if not raw_token or not raw_token.startswith(SERVICE_TOKEN_PREFIX):
        return None
    digest = hash_service_token(raw_token)
    row = session.exec(
        select(ServiceToken).where(ServiceToken.token_hash == digest)
    ).first()
    if row is None or not bool(row.is_active):
        return None
    now = _utcnow()
    if row.expires_at is not None and row.expires_at <= now:
        return None
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() >= 60:
        row.last_used_at = now
        session.add(row)
        session.commit()
    return ServiceTokenIdentity(
        id=int(row.id or 0),
        project_id=int(row.project_id),
        name=str(row.name),
        scopes=tuple(parse_scopes(row.scopes_json)),
    )
