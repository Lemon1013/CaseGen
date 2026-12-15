from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.db import get_session
from app.models.entities import ModelConfig
from app.schemas.models_cfg import (
    DiscoveredModelItem,
    ModelBatchCreateIn,
    ModelBatchCreateOut,
    ModelCreate,
    ModelDiscoverIn,
    ModelDiscoverOut,
    ModelOut,
    ModelPingOut,
    ModelUpdate,
)
from app.services.llm import LLMError, chat_completion, list_remote_models
from app.services.permissions import require_admin

router = APIRouter(prefix="/api/models", tags=["models"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def mask_api_key(api_key: str) -> str:
    if not api_key:
        return "***"
    return "***" + api_key[-4:]


def _clear_default_siblings(session: Session, keep_id: int | None = None) -> None:
    rows = session.exec(
        select(ModelConfig).where(ModelConfig.is_default == True)  # noqa: E712
    ).all()
    for row in rows:
        if keep_id is not None and row.id == keep_id:
            continue
        row.is_default = False
        row.updated_at = _utcnow()
        session.add(row)


def _promote_latest_model(session: Session) -> None:
    replacement = session.exec(
        select(ModelConfig)
        .where(ModelConfig.is_default == False)  # noqa: E712
        .order_by(ModelConfig.id.desc())
    ).first()
    if replacement is not None:
        replacement.is_default = True
        replacement.updated_at = _utcnow()
        session.add(replacement)


def to_model_out(row: ModelConfig) -> ModelOut:
    return ModelOut(
        id=row.id,
        name=row.name,
        base_url=row.base_url,
        api_key=mask_api_key(row.api_key),
        model_name=row.model_name,
        protocol=getattr(row, "protocol", "chat_completions") or "chat_completions",
        is_default=row.is_default,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.post("", response_model=ModelOut)
def create_model(
    body: ModelCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> ModelOut:
    require_admin(request)
    if body.is_default:
        _clear_default_siblings(session)
        session.flush()

    row = ModelConfig(
        name=body.name,
        base_url=body.base_url,
        api_key=body.api_key,
        model_name=body.model_name,
        protocol=body.protocol,
        is_default=body.is_default,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return to_model_out(row)


def _resolve_gateway_credentials(
    session: Session,
    *,
    base_url: str | None,
    api_key: str | None,
    ref_model_id: int | None,
) -> tuple[str, str]:
    ref_row: ModelConfig | None = None
    if ref_model_id is not None:
        ref_row = session.get(ModelConfig, ref_model_id)
        if ref_row is None:
            raise HTTPException(status_code=404, detail="Model not found")

    resolved_url = (base_url or "").strip() or (ref_row.base_url if ref_row else "").strip()
    resolved_key = (api_key or "").strip() or (ref_row.api_key if ref_row else "").strip()
    if not resolved_url:
        raise HTTPException(status_code=400, detail="请填写 Base URL")
    if not resolved_key:
        raise HTTPException(status_code=400, detail="请填写 API Key")
    return resolved_url, resolved_key


def _normalize_gateway_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


@router.post("/discover", response_model=ModelDiscoverOut)
def discover_models(
    body: ModelDiscoverIn,
    request: Request,
    session: Session = Depends(get_session),
) -> ModelDiscoverOut:
    """Fetch available models from an OpenAI-compatible gateway."""
    require_admin(request)
    resolved_url, resolved_key = _resolve_gateway_credentials(
        session,
        base_url=body.base_url,
        api_key=body.api_key,
        ref_model_id=body.model_id,
    )
    try:
        raw_models = list_remote_models(base_url=resolved_url, api_key=resolved_key)
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    items = [DiscoveredModelItem(id=m["id"], owned_by=m.get("owned_by", "")) for m in raw_models]
    return ModelDiscoverOut(models=items, total=len(items))


@router.post("/batch", response_model=ModelBatchCreateOut)
def batch_create_models(
    body: ModelBatchCreateIn,
    request: Request,
    session: Session = Depends(get_session),
) -> ModelBatchCreateOut:
    """Batch-create multiple model configurations sharing one gateway."""
    require_admin(request)
    if not body.items:
        raise HTTPException(status_code=400, detail="请至少选择一个模型")

    resolved_url, resolved_key = _resolve_gateway_credentials(
        session,
        base_url=body.base_url,
        api_key=body.api_key,
        ref_model_id=body.source_model_id,
    )
    norm_url = _normalize_gateway_url(resolved_url)

    existing_rows = session.exec(select(ModelConfig)).all()
    existing_pairs = {
        (_normalize_gateway_url(row.base_url), row.model_name.strip())
        for row in existing_rows
    }

    pending_items: list[tuple[str, str, bool]] = []
    skipped: list[str] = []
    seen_in_batch: set[str] = set()
    has_default = False

    for entry in body.items:
        model_name = (entry.model_name or "").strip()
        if not model_name:
            continue
        if model_name in seen_in_batch:
            skipped.append(model_name)
            continue
        seen_in_batch.add(model_name)

        if body.skip_existing and (norm_url, model_name) in existing_pairs:
            skipped.append(model_name)
            continue

        display_name = (entry.name or "").strip() or model_name
        want_default = bool(entry.is_default) and not has_default
        if want_default:
            has_default = True
        pending_items.append((display_name, model_name, want_default))

    if has_default:
        _clear_default_siblings(session)
        session.flush()

    created_rows: list[ModelConfig] = []
    for display_name, model_name, is_default in pending_items:
        row = ModelConfig(
            name=display_name,
            base_url=resolved_url,
            api_key=resolved_key,
            model_name=model_name,
            protocol=body.protocol,
            is_default=is_default,
        )
        session.add(row)
        created_rows.append(row)

    session.commit()
    for row in created_rows:
        session.refresh(row)

    return ModelBatchCreateOut(
        created=[to_model_out(row) for row in created_rows],
        skipped=skipped,
    )


@router.get("", response_model=List[ModelOut])
def list_models(session: Session = Depends(get_session)) -> list[ModelOut]:
    rows = session.exec(select(ModelConfig).order_by(ModelConfig.id.desc())).all()
    return [to_model_out(r) for r in rows]


@router.get("/{model_id}", response_model=ModelOut)
def get_model(model_id: int, session: Session = Depends(get_session)) -> ModelOut:
    row = session.get(ModelConfig, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    return to_model_out(row)


@router.put("/{model_id}", response_model=ModelOut)
def update_model(
    model_id: int,
    body: ModelUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> ModelOut:
    require_admin(request)
    row = session.get(ModelConfig, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")

    data = body.model_dump(exclude_unset=True)
    if data.get("is_default") is True:
        _clear_default_siblings(session, keep_id=row.id)
        session.flush()
    for key, value in data.items():
        setattr(row, key, value)
    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return to_model_out(row)


@router.delete("/{model_id}")
def delete_model(model_id: int, request: Request, session: Session = Depends(get_session)) -> dict:
    require_admin(request)
    row = session.get(ModelConfig, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    was_default = row.is_default
    session.delete(row)
    session.flush()
    if was_default:
        _promote_latest_model(session)
    session.commit()
    return {"ok": True}


@router.post("/{model_id}/ping", response_model=ModelPingOut)
def ping_model(
    model_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ModelPingOut:
    # Unsafe method that uses the stored plaintext api_key for an outbound
    # call: keep it behind the same admin gate as the other config writes.
    require_admin(request)
    row = session.get(ModelConfig, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    try:
        content, _usage = chat_completion(
            base_url=row.base_url,
            api_key=row.api_key,
            model=row.model_name,
            protocol=getattr(row, "protocol", "chat_completions") or "chat_completions",
            messages=[{"role": "user", "content": "ping"}],
            stream=True,
            max_tokens=32,
            max_retries=1,
            thinking=(
                False
                if row.model_name.lower().startswith("deepseek-v4-")
                else None
            ),
        )
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ModelPingOut(ok=True, content=content)
