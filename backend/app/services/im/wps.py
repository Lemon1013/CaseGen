"""WPS Open Platform IM bot provider implementation (REQ-IM-002)."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from typing import Any, Mapping, Sequence

import httpx

from app.models.im import ImChannel
from app.services.im.base import (
    CreateGroupResult,
    ImError,
    IncomingImMessage,
    SendMessageResult,
    parse_extra_config,
    redact_im_error,
)

# In-process token cache keyed by (base_url, app_id) -> (access_token, expires_at_monotonic)
_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()

DEFAULT_WPS_ENDPOINTS: dict[str, str] = {
    "token": "/oauth2/token",
    "create_chat": "/v7/chats/create",
    "invite_members": "/v7/chats/{chat_id}/members",
    "send_message": "/v7/messages/create",
}


def clear_wps_token_cache() -> None:
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


class WpsImProvider:
    """WPS IM OpenAPI client with configurable private-deployment endpoint overrides."""

    provider_name = "wps"

    def __init__(
        self,
        *,
        channel: ImChannel,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.channel = channel
        self.base_url = (channel.base_url or "").strip().rstrip("/")
        self.app_id = (channel.app_id or "").strip()
        self.app_secret = (channel.app_secret or "").strip()
        self.extra = parse_extra_config(channel.extra_config_json)
        custom_ep = self.extra.get("endpoints") if isinstance(self.extra.get("endpoints"), dict) else {}
        self.endpoints = {
            k: str(custom_ep.get(k) or v)
            for k, v in DEFAULT_WPS_ENDPOINTS.items()
        }
        self._transport = transport
        self._timeout = timeout

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout,
            transport=self._transport,
            trust_env=False,
        )

    def _require_credentials(self) -> None:
        if not self.base_url:
            raise ImError("WPS IM 通道未配置 Base URL")
        if not self.app_id or not self.app_secret:
            raise ImError("WPS IM 通道未配置 AppID 或 AppSecret")

    def _get_access_token(self, *, force_refresh: bool = False) -> str:
        self._require_credentials()
        cache_key = (self.base_url, self.app_id)
        now = time.monotonic()
        if not force_refresh:
            with _TOKEN_LOCK:
                cached = _TOKEN_CACHE.get(cache_key)
                if cached and cached[1] > now + 60:
                    return cached[0]

        url = f"{self.base_url}{self.endpoints['token']}"
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.app_id,
            "client_secret": self.app_secret,
            "app_id": self.app_id,
            "app_secret": self.app_secret,
        }
        try:
            with self._client() as client:
                resp = client.post(url, json=payload, headers={"Accept": "application/json"})
                if resp.status_code >= 400:
                    raise ImError(f"获取 WPS AccessToken 失败 (HTTP {resp.status_code})")
                body = resp.json()
        except ImError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ImError(f"获取 WPS AccessToken 异常: {redact_im_error(str(exc))}") from exc

        data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
        token = str((data or {}).get("access_token") or (data or {}).get("token") or "").strip()
        if not token:
            err_msg = str((body or {}).get("msg") or (body or {}).get("message") or "未返回 access_token")
            raise ImError(f"WPS 鉴权失败: {err_msg[:180]}")

        expires_in = 7200
        try:
            expires_in = max(120, int((data or {}).get("expires_in") or 7200))
        except (TypeError, ValueError):
            expires_in = 7200

        with _TOKEN_LOCK:
            _TOKEN_CACHE[cache_key] = (token, now + expires_in)
        return token

    def _authed_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        token = self._get_access_token()
        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            with self._client() as client:
                resp = client.post(url, json=payload, headers=headers)
                if resp.status_code == 401:
                    # Retry once with fresh token
                    token = self._get_access_token(force_refresh=True)
                    headers["Authorization"] = f"Bearer {token}"
                    resp = client.post(url, json=payload, headers=headers)
                if resp.status_code >= 400:
                    raise ImError(f"WPS 接口调用失败 (HTTP {resp.status_code})")
                parsed = resp.json()
        except ImError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ImError(f"WPS 接口请求异常: {redact_im_error(str(exc))}") from exc

        if isinstance(parsed, dict):
            code = parsed.get("code")
            if code not in (None, 0, "0", "ok", "OK"):
                msg = str(parsed.get("msg") or parsed.get("message") or f"code={code}")
                raise ImError(f"WPS 接口返回业务错误: {msg[:200]}")
            return parsed
        return {"data": parsed}

    def test_connection(self) -> tuple[bool, str]:
        try:
            self._get_access_token(force_refresh=True)
            return True, "WPS IM 机器人凭证校验通过，连接正常"
        except ImError as exc:
            return False, str(exc)

    def create_group(
        self,
        *,
        name: str,
        member_ids: Sequence[str],
        description: str = "",
    ) -> CreateGroupResult:
        clean_members = list(dict.fromkeys(str(m).strip() for m in member_ids if str(m).strip()))
        payload: dict[str, Any] = {
            "name": name.strip()[:100],
            "description": description.strip()[:300],
            "user_ids": clean_members,
        }
        res = self._authed_post(self.endpoints["create_chat"], payload)
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        chat_id = str(
            (data or {}).get("chat_id")
            or (data or {}).get("group_id")
            or (data or {}).get("id")
            or ""
        ).strip()
        if not chat_id:
            raise ImError("WPS 建群成功响应中未返回 chat_id")
        failed = [
            str(x)
            for x in ((data or {}).get("failed_user_ids") or [])
            if x is not None and str(x).strip()
        ]
        invited = [m for m in clean_members if m not in set(failed)]
        return CreateGroupResult(
            chat_id=chat_id,
            chat_name=name.strip()[:100],
            invited_member_ids=invited,
            failed_member_ids=failed,
        )

    def invite_members(self, *, chat_id: str, member_ids: Sequence[str]) -> list[str]:
        clean_members = list(dict.fromkeys(str(m).strip() for m in member_ids if str(m).strip()))
        if not clean_members:
            return []
        path = self.endpoints["invite_members"].replace("{chat_id}", chat_id)
        res = self._authed_post(path, {"chat_id": chat_id, "user_ids": clean_members})
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        failed = {str(x) for x in ((data or {}).get("failed_user_ids") or [])}
        return [m for m in clean_members if m not in failed]

    def send_message(
        self,
        *,
        chat_id: str,
        title: str,
        content_md: str,
        links: Sequence[tuple[str, str]] = (),
    ) -> SendMessageResult:
        lines = [f"**{title}**" if title else "", content_md.strip()]
        for label, url in links:
            if url:
                lines.append(f"- [{label}]({url})")
        full_md = "\n\n".join(p for p in lines if p).strip()

        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "receive_id": chat_id,
            "receive_id_type": "chat_id",
            "msg_type": "markdown",
            "content": {
                "title": title,
                "markdown": full_md,
                "text": full_md,
            },
        }
        res = self._authed_post(self.endpoints["send_message"], payload)
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        msg_id = str(
            (data or {}).get("message_id")
            or (data or {}).get("msg_id")
            or (data or {}).get("id")
            or ""
        ).strip()
        return SendMessageResult(external_msg_id=msg_id)

    def verify_callback(self, headers: Mapping[str, str], raw_body: bytes, secret: str) -> bool:
        clean_secret = (secret or "").strip()
        if not clean_secret:
            return True
        lowered = {k.lower(): v for k, v in headers.items()}
        sig = (
            lowered.get("x-wps-signature")
            or lowered.get("x-im-signature")
            or lowered.get("x-hub-signature-256")
            or ""
        ).strip()
        if not sig:
            return False
        if sig.lower().startswith("sha256="):
            sig = sig[7:]
        expected = hmac.new(clean_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig.lower(), expected.lower())

    def parse_callback_event(self, payload: Mapping[str, Any]) -> IncomingImMessage | None:
        event = payload.get("event") if isinstance(payload.get("event"), Mapping) else payload
        msg = event.get("message") if isinstance(event.get("message"), Mapping) else event
        chat_id = str(msg.get("chat_id") or event.get("chat_id") or "").strip()
        if not chat_id:
            return None
        external_msg_id = str(msg.get("message_id") or msg.get("msg_id") or payload.get("event_id") or "").strip()
        sender = event.get("sender") if isinstance(event.get("sender"), Mapping) else {}
        sender_id = str(sender.get("user_id") or msg.get("sender_id") or "").strip()
        sender_name = str(sender.get("name") or msg.get("sender_name") or "").strip()
        raw_content = msg.get("content")
        if isinstance(raw_content, Mapping):
            text = str(raw_content.get("text") or raw_content.get("markdown") or "").strip()
        else:
            text = str(raw_content or msg.get("text") or "").strip()
        mentions = msg.get("mentions") or event.get("mentions") or []
        mentioned_bot = bool(msg.get("mentioned_bot") or (isinstance(mentions, list) and len(mentions) > 0))
        return IncomingImMessage(
            chat_id=chat_id,
            external_msg_id=external_msg_id,
            sender_im_id=sender_id,
            sender_name=sender_name,
            content=text,
            mentioned_bot=mentioned_bot,
            raw_event_type=str(payload.get("event_type") or event.get("type") or "message"),
        )
