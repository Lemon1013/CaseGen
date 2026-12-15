"""Pluggable IMProvider Protocol and registry (WPS IM first; extensible to WeCom/Feishu/DingTalk)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

import httpx

from app.models.im import ImChannel

_URL_REDACT_RE = re.compile(r"https?://[^\s\)\"']+", re.IGNORECASE)


def redact_im_error(text: str) -> str:
    """Strip URLs from upstream error strings before persisting into DB logs."""
    return _URL_REDACT_RE.sub("<im-gateway>", text or "").strip()[:300]


class ImError(RuntimeError):
    """Raised when an IM provider API request fails."""


@dataclass(frozen=True, slots=True)
class CreateGroupResult:
    chat_id: str
    chat_name: str
    invited_member_ids: list[str] = field(default_factory=list)
    failed_member_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SendMessageResult:
    external_msg_id: str = ""


@dataclass(frozen=True, slots=True)
class IncomingImMessage:
    chat_id: str
    external_msg_id: str
    sender_im_id: str
    sender_name: str
    content: str
    mentioned_bot: bool = False
    raw_event_type: str = "message"


@runtime_checkable
class IMProvider(Protocol):
    provider_name: str

    def test_connection(self) -> tuple[bool, str]:
        ...

    def create_group(
        self,
        *,
        name: str,
        member_ids: Sequence[str],
        description: str = "",
    ) -> CreateGroupResult:
        ...

    def invite_members(self, *, chat_id: str, member_ids: Sequence[str]) -> list[str]:
        ...

    def send_message(
        self,
        *,
        chat_id: str,
        title: str,
        content_md: str,
        links: Sequence[tuple[str, str]] = (),
    ) -> SendMessageResult:
        ...

    def verify_callback(self, headers: Mapping[str, str], raw_body: bytes, secret: str) -> bool:
        ...

    def parse_callback_event(self, payload: Mapping[str, Any]) -> IncomingImMessage | None:
        ...


ProviderFactory = Callable[..., IMProvider]
_REGISTRY: dict[str, ProviderFactory] = {}


def register_im_provider(name: str, factory: ProviderFactory) -> None:
    _REGISTRY[name.strip().lower()] = factory


def list_supported_providers() -> list[str]:
    return sorted(_REGISTRY.keys())


def parse_extra_config(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def get_im_provider(
    channel: ImChannel,
    *,
    transport: httpx.BaseTransport | None = None,
) -> IMProvider:
    key = (channel.provider or "wps").strip().lower()
    factory = _REGISTRY.get(key)
    if factory is None:
        raise ImError(f"暂不支持的 IM 通道类型: {key}")
    return factory(channel=channel, transport=transport)
