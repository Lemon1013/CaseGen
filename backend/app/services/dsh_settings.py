"""Runtime DSH connection and Agent chat settings backed by SystemSetting.

Precedence: SystemSetting database override > environment variable (.env) > code default.
Changes apply immediately to ``app.config`` in memory and survive restarts via SQLite.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from sqlmodel import Session, col, select

from app import config
from app.models.entities import SystemSetting
from app.services import agent_gateway

SettingSource = Literal["database", "env", "default"]

KEY_BASE_URL = "dsh.base_url"
KEY_API_TOKEN = "dsh.api_token"
KEY_AGENT_ENABLED = "dsh.agent_enabled"
KEY_AGENT_PRESET = "dsh.agent_preset"
KEY_FIRST_TOKEN_TIMEOUT = "dsh.agent_first_token_timeout_sec"
KEY_STALL_TIMEOUT = "dsh.agent_stall_timeout_sec"

ALL_DSH_SETTING_KEYS: tuple[str, ...] = (
    KEY_BASE_URL,
    KEY_API_TOKEN,
    KEY_AGENT_ENABLED,
    KEY_AGENT_PRESET,
    KEY_FIRST_TOKEN_TIMEOUT,
    KEY_STALL_TIMEOUT,
)

DEFAULT_DSH_BASE_URL = "http://127.0.0.1:31800/api/v1"
DEFAULT_DSH_API_TOKEN = ""
DEFAULT_AGENT_ENABLED = True
DEFAULT_AGENT_PRESET = ""
DEFAULT_FIRST_TOKEN_TIMEOUT_SEC = 600
DEFAULT_STALL_TIMEOUT_SEC = 300

MIN_FIRST_TOKEN_TIMEOUT_SEC = 30
MIN_STALL_TIMEOUT_SEC = 10
MAX_TIMEOUT_SEC = 3600


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_bool(raw: str, default: bool) -> bool:
    text = raw.strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(raw: str, default: int, minimum: int, maximum: int = MAX_TIMEOUT_SEC) -> int:
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def validate_base_url(value: str) -> str:
    cleaned = (value or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("DSH 服务地址不能为空")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("DSH 服务地址不能包含空格或控制字符")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("DSH 服务地址必须是合法的 http:// 或 https:// 地址")
    if parsed.username or parsed.password:
        raise ValueError("DSH 服务地址不能包含内嵌凭据")
    return cleaned


def validate_api_token(value: str) -> str:
    cleaned = (value or "").strip()
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("DSH API Token 不能包含换行或控制字符")
    if len(cleaned) > 1024:
        raise ValueError("DSH API Token 长度不能超过 1024 字符")
    return cleaned


def validate_agent_preset(value: str) -> str:
    cleaned = (value or "").strip()
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("默认对话预设不能包含换行或控制字符")
    if len(cleaned) > 128:
        raise ValueError("默认对话预设长度不能超过 128 字符")
    return cleaned


def validate_timeout_sec(value: int, *, minimum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label}必须是整数")
    if value < minimum or value > MAX_TIMEOUT_SEC:
        raise ValueError(f"{label}需在 {minimum} ~ {MAX_TIMEOUT_SEC} 秒之间")
    return value


def _env_baseline() -> tuple[dict[str, Any], dict[str, SettingSource]]:
    env_url = os.getenv("DSH_BASE_URL")
    env_token = os.getenv("DSH_API_TOKEN")
    env_enabled = os.getenv("AGENT_ENABLED")
    env_preset = os.getenv("AGENT_PRESET")
    env_first = os.getenv("AGENT_FIRST_TOKEN_TIMEOUT_SEC")
    env_stall = os.getenv("AGENT_STALL_TIMEOUT_SEC")

    values: dict[str, Any] = {
        "dsh_base_url": (env_url or DEFAULT_DSH_BASE_URL).strip().rstrip("/") or DEFAULT_DSH_BASE_URL,
        "dsh_api_token": (env_token or DEFAULT_DSH_API_TOKEN).strip(),
        "agent_enabled": _parse_bool(env_enabled, DEFAULT_AGENT_ENABLED)
        if env_enabled is not None
        else DEFAULT_AGENT_ENABLED,
        "agent_preset": (env_preset or DEFAULT_AGENT_PRESET).strip(),
        "agent_first_token_timeout_sec": _parse_int(
            env_first, DEFAULT_FIRST_TOKEN_TIMEOUT_SEC, MIN_FIRST_TOKEN_TIMEOUT_SEC
        )
        if env_first is not None
        else DEFAULT_FIRST_TOKEN_TIMEOUT_SEC,
        "agent_stall_timeout_sec": _parse_int(
            env_stall, DEFAULT_STALL_TIMEOUT_SEC, MIN_STALL_TIMEOUT_SEC
        )
        if env_stall is not None
        else DEFAULT_STALL_TIMEOUT_SEC,
    }
    sources: dict[str, SettingSource] = {
        "dsh_base_url": "env" if env_url is not None and env_url.strip() else "default",
        "dsh_api_token": "env" if env_token is not None and env_token.strip() else "default",
        "agent_enabled": "env" if env_enabled is not None and env_enabled.strip() else "default",
        "agent_preset": "env" if env_preset is not None and env_preset.strip() else "default",
        "agent_first_token_timeout_sec": "env" if env_first is not None and env_first.strip() else "default",
        "agent_stall_timeout_sec": "env" if env_stall is not None and env_stall.strip() else "default",
    }
    return values, sources


def _load_db_rows(session: Session) -> dict[str, SystemSetting]:
    rows = session.exec(
        select(SystemSetting).where(col(SystemSetting.key).in_(ALL_DSH_SETTING_KEYS))
    ).all()
    return {row.key: row for row in rows}


def _resolve_settings(session: Session) -> tuple[
    dict[str, Any],
    dict[str, SettingSource],
    dict[str, Any],
    bool,
    Optional[datetime],
]:
    env_values, env_sources = _env_baseline()
    values = dict(env_values)
    sources = dict(env_sources)
    rows = _load_db_rows(session)

    if KEY_BASE_URL in rows:
        raw_url = (rows[KEY_BASE_URL].value or "").strip().rstrip("/")
        if raw_url:
            values["dsh_base_url"] = raw_url
            sources["dsh_base_url"] = "database"
    if KEY_API_TOKEN in rows:
        values["dsh_api_token"] = (rows[KEY_API_TOKEN].value or "").strip()
        sources["dsh_api_token"] = "database"
    if KEY_AGENT_ENABLED in rows:
        values["agent_enabled"] = _parse_bool(rows[KEY_AGENT_ENABLED].value or "", env_values["agent_enabled"])
        sources["agent_enabled"] = "database"
    if KEY_AGENT_PRESET in rows:
        values["agent_preset"] = (rows[KEY_AGENT_PRESET].value or "").strip()
        sources["agent_preset"] = "database"
    if KEY_FIRST_TOKEN_TIMEOUT in rows:
        values["agent_first_token_timeout_sec"] = _parse_int(
            rows[KEY_FIRST_TOKEN_TIMEOUT].value or "",
            env_values["agent_first_token_timeout_sec"],
            MIN_FIRST_TOKEN_TIMEOUT_SEC,
        )
        sources["agent_first_token_timeout_sec"] = "database"
    if KEY_STALL_TIMEOUT in rows:
        values["agent_stall_timeout_sec"] = _parse_int(
            rows[KEY_STALL_TIMEOUT].value or "",
            env_values["agent_stall_timeout_sec"],
            MIN_STALL_TIMEOUT_SEC,
        )
        sources["agent_stall_timeout_sec"] = "database"

    updated_at = max((row.updated_at for row in rows.values()), default=None)
    return values, sources, env_values, bool(rows), updated_at


def _sync_runtime_config(
    values: dict[str, Any],
    *,
    keys_to_sync: Optional[set[str]] = None,
    reset_auth_circuit: bool = False,
) -> None:
    if keys_to_sync is None or KEY_BASE_URL in keys_to_sync:
        config.DSH_BASE_URL = str(values["dsh_base_url"]).rstrip("/")
    if keys_to_sync is None or KEY_API_TOKEN in keys_to_sync:
        config.DSH_API_TOKEN = str(values["dsh_api_token"]).strip()
    if keys_to_sync is None or KEY_AGENT_ENABLED in keys_to_sync:
        config.AGENT_ENABLED = bool(values["agent_enabled"])
    if keys_to_sync is None or KEY_AGENT_PRESET in keys_to_sync:
        config.AGENT_PRESET = str(values["agent_preset"]).strip()
    if keys_to_sync is None or KEY_FIRST_TOKEN_TIMEOUT in keys_to_sync:
        config.AGENT_FIRST_TOKEN_TIMEOUT_SEC = int(values["agent_first_token_timeout_sec"])
    if keys_to_sync is None or KEY_STALL_TIMEOUT in keys_to_sync:
        config.AGENT_STALL_TIMEOUT_SEC = int(values["agent_stall_timeout_sec"])
    if reset_auth_circuit:
        agent_gateway.auth_circuit.reset()


def apply_dsh_settings(
    session: Session,
    *,
    force_all: bool = False,
    reset_auth_circuit: bool = False,
) -> dict[str, Any]:
    """Load persisted DSH overrides and apply them to ``app.config`` in memory.

    When ``force_all`` is False (default on startup), only keys explicitly
    persisted in ``SystemSetting`` are written to ``app.config`` so process-level
    overrides (including test monkeypatches) remain intact.
    """
    rows = _load_db_rows(session)
    values, _, _, _, _ = _resolve_settings(session)
    keys_to_sync = None if force_all else set(rows.keys())
    if keys_to_sync is None or keys_to_sync or reset_auth_circuit:
        _sync_runtime_config(
            values,
            keys_to_sync=keys_to_sync,
            reset_auth_circuit=reset_auth_circuit,
        )
    return values


def _upsert_setting(session: Session, key: str, value: str, now: datetime) -> None:
    row = session.get(SystemSetting, key)
    if row is None:
        row = SystemSetting(key=key, value=value, updated_at=now)
    else:
        row.value = value
        row.updated_at = now
    session.add(row)


def build_settings_payload(session: Session) -> dict[str, Any]:
    values, sources, env_values, has_overrides, updated_at = _resolve_settings(session)
    return {
        "dsh_base_url": values["dsh_base_url"],
        "has_dsh_api_token": bool(values["dsh_api_token"]),
        "agent_enabled": values["agent_enabled"],
        "agent_preset": values["agent_preset"],
        "agent_first_token_timeout_sec": values["agent_first_token_timeout_sec"],
        "agent_stall_timeout_sec": values["agent_stall_timeout_sec"],
        "sources": sources,
        "env_defaults": {
            "dsh_base_url": env_values["dsh_base_url"],
            "has_dsh_api_token": bool(env_values["dsh_api_token"]),
            "agent_enabled": env_values["agent_enabled"],
            "agent_preset": env_values["agent_preset"],
            "agent_first_token_timeout_sec": env_values["agent_first_token_timeout_sec"],
            "agent_stall_timeout_sec": env_values["agent_stall_timeout_sec"],
        },
        "has_overrides": has_overrides,
        "updated_at": updated_at,
    }


def save_dsh_settings(
    session: Session,
    *,
    dsh_base_url: Optional[str] = None,
    dsh_api_token: Optional[str] = None,
    clear_dsh_api_token: bool = False,
    agent_enabled: Optional[bool] = None,
    agent_preset: Optional[str] = None,
    agent_first_token_timeout_sec: Optional[int] = None,
    agent_stall_timeout_sec: Optional[int] = None,
) -> dict[str, Any]:
    now = _utcnow()
    auth_changed = False

    if dsh_base_url is not None:
        validated_url = validate_base_url(dsh_base_url)
        _upsert_setting(session, KEY_BASE_URL, validated_url, now)
        auth_changed = True

    if clear_dsh_api_token:
        _upsert_setting(session, KEY_API_TOKEN, "", now)
        auth_changed = True
    elif dsh_api_token is not None:
        validated_token = validate_api_token(dsh_api_token)
        if validated_token:
            _upsert_setting(session, KEY_API_TOKEN, validated_token, now)
            auth_changed = True

    if agent_enabled is not None:
        _upsert_setting(session, KEY_AGENT_ENABLED, "true" if agent_enabled else "false", now)

    if agent_preset is not None:
        validated_preset = validate_agent_preset(agent_preset)
        _upsert_setting(session, KEY_AGENT_PRESET, validated_preset, now)

    if agent_first_token_timeout_sec is not None:
        validated_first = validate_timeout_sec(
            agent_first_token_timeout_sec,
            minimum=MIN_FIRST_TOKEN_TIMEOUT_SEC,
            label="首 Token 超时时间",
        )
        _upsert_setting(session, KEY_FIRST_TOKEN_TIMEOUT, str(validated_first), now)

    if agent_stall_timeout_sec is not None:
        validated_stall = validate_timeout_sec(
            agent_stall_timeout_sec,
            minimum=MIN_STALL_TIMEOUT_SEC,
            label="无响应卡死超时时间",
        )
        _upsert_setting(session, KEY_STALL_TIMEOUT, str(validated_stall), now)

    session.commit()
    apply_dsh_settings(session, reset_auth_circuit=auth_changed)
    return build_settings_payload(session)


def reset_dsh_settings(session: Session) -> dict[str, Any]:
    rows = session.exec(
        select(SystemSetting).where(col(SystemSetting.key).in_(ALL_DSH_SETTING_KEYS))
    ).all()
    for row in rows:
        session.delete(row)
    session.commit()
    apply_dsh_settings(session, force_all=True, reset_auth_circuit=True)
    return build_settings_payload(session)


def resolve_probe_target(
    session: Session,
    *,
    dsh_base_url: Optional[str] = None,
    dsh_api_token: Optional[str] = None,
    clear_dsh_api_token: bool = False,
) -> tuple[str, str]:
    values, _, _, _, _ = _resolve_settings(session)
    target_url = (
        validate_base_url(dsh_base_url)
        if dsh_base_url is not None and dsh_base_url.strip()
        else validate_base_url(str(values["dsh_base_url"]))
    )
    if clear_dsh_api_token:
        target_token = ""
    elif dsh_api_token is not None and dsh_api_token.strip():
        target_token = validate_api_token(dsh_api_token)
    else:
        target_token = str(values["dsh_api_token"]).strip()
    return target_url, target_token
