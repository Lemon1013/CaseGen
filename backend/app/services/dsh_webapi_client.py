"""Reusable HTTP client for toddpan/dsh-webapi (dsh-web-service) REST endpoints (REQ-DSH-WEBAPI-001).

Covers the management / inspection / configuration surface documented in
https://github.com/toddpan/dsh-webapi/blob/main/README.md:
- System:   GET /system/status
- Models:   GET /models, GET /models/default, PUT /models/default
- Catalog:  GET /providers, GET /presets, GET /skills
- Settings: GET /settings, PATCH /settings/:namespace

Automatically handles:
- ``{ok, data, timestamp}`` standard response envelope unwrapping;
- ``*.lvh.me`` / ``*.localtest.me`` / ``*.localhost`` loopback routing & local TLS via
  ``prepare_loopback_request``;
- DshHub auto-sleep wake-up 502/503 exponential backoff retries;
- Process-wide ``MockTransport`` test seam via ``set_default_transport``.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional
from urllib.parse import quote

import httpx

from app.services.llm_http import prepare_loopback_request, select_environment_proxy

_default_transport: httpx.BaseTransport | None = None
_WAKEUP_RETRY_STATUS = frozenset({502, 503})
_WAKEUP_MAX_RETRIES = 4
_WAKEUP_INITIAL_BACKOFF_SEC = 1.5


def set_default_transport(transport: httpx.BaseTransport | None) -> None:
    """Install (or clear) a process-wide MockTransport for unit tests."""
    global _default_transport
    _default_transport = transport


class DshWebApiError(RuntimeError):
    """Sanitized error raised when a dsh-web-service request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        error_code: str = "dsh_webapi_error",
    ) -> None:
        self.status_code = int(status_code)
        self.error_code = str(error_code or "dsh_webapi_error")
        super().__init__(message)


def normalize_model_ref(provider: str, model_id: str) -> str:
    """Format a canonical ``provider/model`` reference for DSH / CaseGen."""
    p = (provider or "").strip()
    m = (model_id or "").strip()
    if not m:
        return ""
    if p and not m.startswith(p + "/"):
        return f"{p}/{m}"
    return m


class DshWebApiClient:
    """Sync HTTP client for one DSH Web Service instance (``base_url`` = ``.../api/v1``)."""

    def __init__(
        self,
        *,
        base_url: str,
        api_token: str = "",
        timeout_sec: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_token = (api_token or "").strip()
        self.timeout_sec = max(5.0, float(timeout_sec))
        self.transport = transport

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise DshWebApiError(
                "尚未配置 DSH Web API 地址（base_url）",
                status_code=400,
                error_code="missing_base_url",
            )
        return f"{self.base_url}/{path.lstrip('/')}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Mapping[str, Any]] = None,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        url = self._url(path)
        client_transport = self.transport if self.transport is not None else _default_transport
        effective_url, effective_headers, extensions, verify_tls = prepare_loopback_request(
            url,
            self._headers(),
            using_custom_transport=(client_transport is not None),
        )
        max_attempts = 1 + max(0, int(_WAKEUP_MAX_RETRIES))
        resp: Optional[httpx.Response] = None

        for attempt in range(max_attempts):
            owned_transport: httpx.BaseTransport | None = None
            active_transport = client_transport
            try:
                if active_transport is None:
                    proxy = None if not verify_tls else select_environment_proxy(effective_url)
                    owned_transport = httpx.HTTPTransport(
                        proxy=proxy, verify=verify_tls, trust_env=verify_tls
                    )
                    active_transport = owned_transport
                with httpx.Client(
                    timeout=httpx.Timeout(
                        connect=10.0, read=self.timeout_sec, write=20.0, pool=10.0
                    ),
                    transport=active_transport,
                    verify=verify_tls,
                    trust_env=verify_tls,
                ) as client:
                    resp = client.request(
                        method,
                        effective_url,
                        params=dict(params) if params else None,
                        json=dict(json_body) if json_body is not None else None,
                        headers=effective_headers,
                        extensions=extensions or None,
                    )
            except httpx.TimeoutException:
                raise DshWebApiError(
                    "连接 DSH Web API 超时", status_code=504, error_code="timeout"
                ) from None
            except httpx.HTTPError:
                raise DshWebApiError(
                    "无法连接 DSH Web API，请检查实例状态与地址配置",
                    status_code=502,
                    error_code="network_error",
                ) from None
            finally:
                if owned_transport is not None:
                    try:
                        owned_transport.close()
                    except Exception:
                        pass

            if resp.status_code in _WAKEUP_RETRY_STATUS and attempt < max_attempts - 1:
                delay = max(0.0, float(_WAKEUP_INITIAL_BACKOFF_SEC)) * (2 ** attempt)
                if delay > 0:
                    time.sleep(delay)
                continue
            break

        assert resp is not None
        if resp.status_code == 204:
            return None

        try:
            payload = resp.json()
        except ValueError:
            payload = None

        if resp.status_code >= 400 or (isinstance(payload, Mapping) and payload.get("ok") is False):
            err_code = "http_error"
            detail = ""
            if isinstance(payload, Mapping):
                err_obj = payload.get("error")
                if isinstance(err_obj, Mapping):
                    err_code = str(err_obj.get("code") or err_code)
                    detail = str(err_obj.get("message") or "").strip()
                elif isinstance(err_obj, str):
                    err_code = err_obj
                detail = detail or str(payload.get("message") or payload.get("detail") or "").strip()
            if resp.status_code == 401:
                msg = detail or "DSH 实例鉴权失败，请检查数据令牌（dshk_ / dsk_）"
                err_code = "unauthorized"
            elif resp.status_code == 403:
                msg = detail or "DSH 实例拒绝访问（令牌与空间不匹配或无权限）"
                err_code = "forbidden"
            elif resp.status_code == 404:
                msg = detail or "DSH 实例接口不存在（请确认镜像已内置 dsh-web-service）"
                err_code = "not_found"
            else:
                msg = detail or f"DSH Web API 返回错误（HTTP {resp.status_code}）"
            raise DshWebApiError(msg, status_code=resp.status_code, error_code=err_code)

        if isinstance(payload, Mapping) and "ok" in payload and "data" in payload:
            return payload.get("data")
        return payload if payload is not None else {}

    # ------------------------------------------------------------------
    # System
    # ------------------------------------------------------------------

    def get_system_status(self) -> dict[str, Any]:
        """GET /system/status"""
        data = self._request("GET", "/system/status")
        return dict(data) if isinstance(data, Mapping) else {}

    # ------------------------------------------------------------------
    # Models, Providers, Presets, Skills
    # ------------------------------------------------------------------

    def list_models(self) -> dict[str, Any]:
        """GET /models -> ``{defaultModel, models: [...]}``"""
        data = self._request("GET", "/models")
        if isinstance(data, Mapping):
            models_raw = data.get("models")
            models = (
                [dict(m) for m in models_raw if isinstance(m, Mapping)]
                if isinstance(models_raw, list)
                else []
            )
            default_model = data.get("defaultModel") or data.get("default_model") or ""
            return {"defaultModel": default_model, "models": models}
        return {"defaultModel": "", "models": []}

    def get_default_model(self) -> dict[str, Any]:
        """GET /models/default"""
        data = self._request("GET", "/models/default")
        return dict(data) if isinstance(data, Mapping) else {"model": data}

    def set_default_model(
        self,
        *,
        model: str,
        provider: Optional[str] = None,
    ) -> dict[str, Any]:
        """PUT /models/default — switch the instance's global default model."""
        clean_model = (model or "").strip()
        clean_provider = (provider or "").strip()
        if not clean_model:
            raise DshWebApiError("model 不能为空", status_code=422, error_code="invalid_request")
        # If caller passed ``provider/model`` without explicit provider, split first segment
        if not clean_provider and "/" in clean_model:
            first, _, rest = clean_model.partition("/")
            if first.strip() and rest.strip():
                clean_provider = first.strip()
                clean_model = rest.strip()
        body: dict[str, Any] = {"model": clean_model}
        if clean_provider:
            body["provider"] = clean_provider
        data = self._request("PUT", "/models/default", json_body=body)
        return dict(data) if isinstance(data, Mapping) else {"result": data}

    def list_providers(self) -> list[dict[str, Any]]:
        """GET /providers"""
        data = self._request("GET", "/providers")
        if isinstance(data, list):
            return [dict(p) for p in data if isinstance(p, Mapping)]
        if isinstance(data, Mapping):
            items = data.get("providers")
            if isinstance(items, list):
                return [dict(p) for p in items if isinstance(p, Mapping)]
        return []

    def list_presets(self) -> list[dict[str, Any]]:
        """GET /presets"""
        data = self._request("GET", "/presets")
        if isinstance(data, list):
            return [dict(p) for p in data if isinstance(p, Mapping)]
        if isinstance(data, Mapping):
            items = data.get("presets")
            if isinstance(items, list):
                return [dict(p) for p in items if isinstance(p, Mapping)]
        return []

    def list_skills(self, *, root: Optional[str] = None) -> list[dict[str, Any]]:
        """GET /skills"""
        params = {"root": root} if root else None
        data = self._request("GET", "/skills", params=params)
        if isinstance(data, list):
            return [dict(s) for s in data if isinstance(s, Mapping)]
        if isinstance(data, Mapping):
            items = data.get("skills")
            if isinstance(items, list):
                return [dict(s) for s in items if isinstance(s, Mapping)]
        return []

    # ------------------------------------------------------------------
    # Settings namespaces (for future / advanced config extensions)
    # ------------------------------------------------------------------

    def list_settings(self) -> dict[str, Any]:
        """GET /settings"""
        data = self._request("GET", "/settings")
        return dict(data) if isinstance(data, Mapping) else {}

    def patch_settings(self, namespace: str, patch: Mapping[str, Any]) -> dict[str, Any]:
        """PATCH /settings/:namespace"""
        ns = quote(str(namespace or "").strip(), safe="")
        if not ns:
            raise DshWebApiError("namespace 不能为空", status_code=422, error_code="invalid_request")
        data = self._request("PATCH", f"/settings/{ns}", json_body=patch)
        return dict(data) if isinstance(data, Mapping) else {}
