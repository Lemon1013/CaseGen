"""HTTP client for DshHub Service Space Machine API (/api/service/v1/*) (REQ-DSHHUB-002)."""

from __future__ import annotations

from typing import Any, Mapping, Optional
from urllib.parse import quote, urlsplit

import httpx

from app.models.entities import ModelConfig
from app.services.llm_http import prepare_loopback_request, select_environment_proxy

_default_transport: httpx.BaseTransport | None = None


def set_default_transport(transport: httpx.BaseTransport | None) -> None:
    """Install (or clear) a process-wide MockTransport for unit tests."""
    global _default_transport
    _default_transport = transport


class DshHubError(RuntimeError):
    """Structured error from DshHub machine API."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        error_code: str = "dshhub_error",
    ) -> None:
        self.status_code = int(status_code)
        self.error_code = str(error_code or "dshhub_error")
        super().__init__(message)


_ERROR_HINTS: dict[str, str] = {
    "invalid_request": "请求参数校验失败",
    "model_invalid": "模型配置不合法（请检查 protocol 与 base_url 是否匹配）",
    "model_required": "未提供模型配置且该镜像未设置默认模型",
    "unauthorized": "DshHub 管理令牌（dshm_）缺失、无效或已吊销",
    "not_found": "DshHub 服务空间不存在或不属于当前客户端",
    "slug_taken": "该子域名（slug）已被占用，请更换后重试",
    "image_missing": "指定镜像未在 DshHub 平台登记，无法推断默认模型",
    "invalid_state": "空间当前状态不允许该操作，请刷新状态后重试",
    "too_many_pending": "同时创建中的空间数已达上限（5 个），请稍候",
    "rate_limited": "请求触发 DshHub 限流（60 次/分钟），请稍后重试",
    "provision_failed": "DshHub 建/删容器失败，请查看 last_error 后重试",
}


def build_dshhub_model_from_casegen(
    model_row: ModelConfig,
    *,
    context_window: Optional[int] = None,
    max_tokens: Optional[int] = None,
) -> dict[str, Any]:
    """Convert a CaseGen ModelConfig row into a DshHub service space model payload."""
    base_url = (model_row.base_url or "").strip().rstrip("/")
    parsed = urlsplit(base_url)
    host = (parsed.hostname or "").lower()
    lower_url = base_url.lower()
    raw_proto = (model_row.protocol or "").strip().lower()

    is_deepseek_official = host == "api.deepseek.com"
    is_anthropic = "anthropic" in lower_url or raw_proto == "anthropic"
    protocol = "anthropic" if is_anthropic else "openai"

    payload: dict[str, Any] = {
        "provider": "deepseek" if is_deepseek_official else "custom",
        "protocol": protocol,
        "base_url": base_url or None,
        "model": (model_row.model_name or "").strip(),
        "credential_ref": "DEEPSEEK_API_KEY" if is_deepseek_official else "CASEGEN_MODEL_KEY",
        "api_key": (model_row.api_key or "").strip(),
    }
    if context_window is not None:
        payload["context_window"] = int(context_window)
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    return payload


class DshHubClient:
    """Thin sync wrapper around DshHub's /api/service/v1/* endpoints (Bearer dshm_)."""

    def __init__(
        self,
        *,
        console_url: str,
        management_token: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.console_url = (console_url or "").strip().rstrip("/")
        self.management_token = (management_token or "").strip()
        self.transport = transport

    def _headers(self) -> dict[str, str]:
        if not self.management_token:
            raise DshHubError(
                "尚未配置 DshHub 管理令牌（dshm_）",
                status_code=400,
                error_code="missing_token",
            )
        return {
            "Authorization": f"Bearer {self.management_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _url(self, path: str) -> str:
        if not self.console_url:
            raise DshHubError(
                "尚未配置 DshHub 控制台地址（Console URL）",
                status_code=400,
                error_code="missing_console_url",
            )
        return f"{self.console_url}/{path.lstrip('/')}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Mapping[str, Any]] = None,
        timeout_sec: float = 30.0,
    ) -> Any:
        url = self._url(path)
        headers = self._headers()
        client_transport = self.transport if self.transport is not None else _default_transport
        effective_url, effective_headers, extensions, verify_tls = prepare_loopback_request(
            url, headers, using_custom_transport=(client_transport is not None)
        )
        owned_transport: httpx.BaseTransport | None = None
        try:
            if client_transport is None:
                proxy = None if not verify_tls else select_environment_proxy(effective_url)
                owned_transport = httpx.HTTPTransport(
                    proxy=proxy, verify=verify_tls, trust_env=verify_tls
                )
                client_transport = owned_transport
            with httpx.Client(
                timeout=httpx.Timeout(connect=10.0, read=timeout_sec, write=20.0, pool=10.0),
                transport=client_transport,
                verify=verify_tls,
                trust_env=verify_tls,
            ) as client:
                resp = client.request(
                    method,
                    effective_url,
                    json=dict(json_body) if json_body is not None else None,
                    headers=effective_headers,
                    extensions=extensions or None,
                )
        except httpx.TimeoutException:
            raise DshHubError("连接 DshHub 控制台超时", status_code=504, error_code="timeout") from None
        except httpx.HTTPError:
            raise DshHubError("无法连接 DshHub 控制台，请检查地址与网络连通性", status_code=502, error_code="network_error") from None
        finally:
            if owned_transport is not None:
                try:
                    owned_transport.close()
                except Exception:
                    pass

        if resp.status_code == 204:
            return None

        try:
            data = resp.json()
        except ValueError:
            data = None

        if resp.status_code >= 400:
            err_code = "http_error"
            detail_msg = ""
            if isinstance(data, Mapping):
                err_code = str(data.get("error") or err_code)
                detail_msg = str(data.get("message") or data.get("detail") or "").strip()
            hint = _ERROR_HINTS.get(err_code, f"DshHub 返回错误（HTTP {resp.status_code}）")
            msg = f"{hint}：{detail_msg}" if detail_msg else hint
            raise DshHubError(msg, status_code=resp.status_code, error_code=err_code)

        return data if data is not None else {}

    def test_connection(self) -> tuple[bool, str]:
        try:
            spaces = self.list_spaces()
            return True, f"DshHub 连接成功，当前客户端已托管 {len(spaces)} 个服务空间"
        except DshHubError as exc:
            return False, str(exc)

    def list_spaces(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/api/service/v1/spaces")
        spaces = data.get("spaces") if isinstance(data, Mapping) else None
        return [dict(item) for item in spaces if isinstance(item, Mapping)] if isinstance(spaces, list) else []

    def create_space(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = self._request("POST", "/api/service/v1/spaces", json_body=payload)
        return dict(data) if isinstance(data, Mapping) else {}

    def get_space(self, remote_space_id: str) -> dict[str, Any]:
        sid = quote(str(remote_space_id).strip(), safe="")
        data = self._request("GET", f"/api/service/v1/spaces/{sid}")
        return dict(data) if isinstance(data, Mapping) else {}

    def retry_space(self, remote_space_id: str) -> dict[str, Any]:
        sid = quote(str(remote_space_id).strip(), safe="")
        data = self._request("POST", f"/api/service/v1/spaces/{sid}/retry")
        return dict(data) if isinstance(data, Mapping) else {}

    def delete_space(self, remote_space_id: str) -> None:
        sid = quote(str(remote_space_id).strip(), safe="")
        # Sync container + volume deletion can take >10s (doc §5.5 / §13)
        self._request("DELETE", f"/api/service/v1/spaces/{sid}", timeout_sec=60.0)

    def list_keys(self, remote_space_id: str) -> list[dict[str, Any]]:
        sid = quote(str(remote_space_id).strip(), safe="")
        data = self._request("GET", f"/api/service/v1/spaces/{sid}/keys")
        keys = data.get("keys") if isinstance(data, Mapping) else None
        return [dict(item) for item in keys if isinstance(item, Mapping)] if isinstance(keys, list) else []

    def create_key(self, remote_space_id: str, *, label: str = "extra") -> dict[str, Any]:
        sid = quote(str(remote_space_id).strip(), safe="")
        data = self._request(
            "POST",
            f"/api/service/v1/spaces/{sid}/keys",
            json_body={"label": (label or "extra").strip()[:64]},
        )
        return dict(data) if isinstance(data, Mapping) else {}

    def revoke_key(self, remote_space_id: str, key_id: str) -> None:
        sid = quote(str(remote_space_id).strip(), safe="")
        kid = quote(str(key_id).strip(), safe="")
        self._request("DELETE", f"/api/service/v1/spaces/{sid}/keys/{kid}")
