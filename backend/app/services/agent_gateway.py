"""DSH session-plane gateway shared by chat and pipeline review.

Single responsibility: speak HTTP to the local DSH web-service plugin and hand
back sanitized, filtered events.  Nothing here touches the database, the SSE
broker, or the browser contract; caller services own those.

Design references:

- docs/superpowers/specs/2026-11-04-dsh-agent-integration-design.md §3.3/§6/§8
- backend/app/services/llm.py & knowledge_providers (client build + error hygiene)

Hard rules implemented in this module:

1. Process data never leaves the backend.  ``reasoning`` is user-approved
   and forwarded as its own kind; a ``tool_call`` yields only a boundary
   event and, for whitelisted names, fixed anonymized copy — never its name,
   arguments or result.  ``tool_result`` frames are counted and dropped.
   No raw tool text reaches any return value, log record or database row.
2. Errors never interpolate raw exception text, DSH response bodies, URLs or
   proxy credentials.  Only whitelisted primitives (category, http_status,
   retryable, error_type) plus fixed Chinese copy leave this module.
3. A prompt is never retried automatically.  Re-sending ``prompt-stream``
   re-runs the whole agent turn, so every transport failure surfaces exactly
   once and the caller decides what to do.
4. Sync httpx only, matching ``llm.py`` and the external knowledge providers.
   Callers run inside a worker thread and must not hold a DB session.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, Union
from urllib.parse import quote

import httpx

from app import config
from app.services.llm_http import prepare_loopback_request, select_environment_proxy

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

_ERROR_CATEGORIES = frozenset({
    "unknown",
    "configuration",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "busy",
    "timeout",
    "network_error",
    "http_error",
    "stream_error",
    "bad_response",
    "permission_denied",
    "cancelled",
})

# Mirrors llm._SAFE_ERROR_TYPES: only these type names may be exported.
_SAFE_ERROR_TYPES = frozenset({
    "AgentGatewayError",
    "RuntimeError",
    "ValueError",
    "TypeError",
    "KeyError",
    "IndexError",
    "OSError",
    "TimeoutError",
    "Exception",
})

_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
# DshHub service spaces auto-sleep and return 502/503 while Traefik wakes the container (§6.2-6.3).
_WAKEUP_RETRY_STATUS = frozenset({502, 503})
_WAKEUP_MAX_RETRIES = 4
_WAKEUP_INITIAL_BACKOFF_SEC = 1.5

_STATUS_CATEGORY: dict[int, str] = {
    400: "bad_response",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "bad_response",
    409: "conflict",
    422: "bad_response",
    501: "http_error",
}

# Fixed, user-presentable copy.  Only ``{status}`` (an int) is ever
# interpolated into these strings; no DSH text, URL or header is.
_CATEGORY_MESSAGE: dict[str, str] = {
    "configuration": "DSH 客户端配置无效，请检查 DSH_BASE_URL 与代理环境变量。",
    "unauthorized": "DSH 鉴权失败，请检查 DSH_API_TOKEN 与 DSH 服务端配置。",
    "forbidden": "DSH 拒绝了该操作，请检查会话权限设置。",
    "not_found": "DSH 会话不存在，请重新发起对话以创建新会话。",
    "conflict": "DSH 会话正忙，请等待本轮结束或先取消。",
    "busy": "DSH 会话正忙，请等待本轮结束或先取消。",
    "timeout": "DSH 响应超时，请稍后重试。",
    "network_error": "无法连接本地 DSH 服务，请确认其已启动并检查 DSH_BASE_URL。",
    "http_error": "DSH 服务返回错误状态，请稍后重试。",
    "stream_error": "DSH 流式响应中断，本轮回答可能不完整。",
    "bad_response": "DSH 返回的数据格式无法解析。",
    "permission_denied": "DSH 会话权限压降失败，已终止本次会话创建以避免越权。",
    "cancelled": "本轮对话已取消。",
    "unknown": "DSH 调用失败，请稍后重试。",
}


def _category_message(category: str, http_status: int | None = None) -> str:
    """Return fixed copy for a category, optionally suffixed with an int status."""

    base = _CATEGORY_MESSAGE.get(category, _CATEGORY_MESSAGE["unknown"])
    if http_status is not None and category in {"http_error", "bad_response"}:
        return f"{base}（HTTP {int(http_status)}）"
    return base


class AgentGatewayError(RuntimeError):
    """Safe diagnostics for a failed DSH call.

    ``message`` is always one of the fixed strings in ``_CATEGORY_MESSAGE`` so
    it can be shown to an end user verbatim.
    """

    def __init__(
        self,
        message: str = "",
        *,
        category: str = "unknown",
        http_status: int | None = None,
        retryable: bool = False,
    ) -> None:
        self.category = (
            category if type(category) is str and category in _ERROR_CATEGORIES else "unknown"
        )
        self.http_status = (
            http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        )
        self.retryable = retryable if type(retryable) is bool else False
        super().__init__(message or _category_message(self.category, self.http_status))


def safe_agent_error(exc: BaseException) -> dict[str, Any]:
    """Export only validated primitives, never exception text or payloads."""

    name = type(exc).__name__
    error_type = name if name in _SAFE_ERROR_TYPES else "Exception"
    if not isinstance(exc, AgentGatewayError):
        return {"category": "unexpected_error", "error_type": error_type}
    # Revalidate: a caller may have mutated the attributes after construction.
    safe = AgentGatewayError(
        category=exc.category, http_status=exc.http_status, retryable=exc.retryable
    )
    return {
        "category": safe.category,
        "http_status": safe.http_status,
        "retryable": safe.retryable,
        "error_type": error_type,
    }


def _http_client_error(exc: Exception) -> AgentGatewayError:
    # Keep the llm.py / knowledge_providers style: raw constructor errors
    # can include a proxy URL with credentials, so never interpolate them.
    if isinstance(exc, ImportError):
        logger.warning("DSH HTTP client initialization failed: missing proxy dependency.")
    else:
        logger.warning("DSH HTTP client configuration is invalid.")
    return AgentGatewayError(_category_message("configuration"), category="configuration")


# ---------------------------------------------------------------------------
# Auth circuit breaker
# ---------------------------------------------------------------------------


class AuthCircuitBreaker:
    """Trips after consecutive 401s so a misconfigured token cannot hot-loop.

    DSH ships ``authEnabled=false`` today; the breaker exists for the day an
    operator turns authentication on with a stale ``DSH_API_TOKEN``.
    """

    def __init__(self, threshold: int = 2, cooldown_sec: float = 300.0) -> None:
        self._threshold = max(1, int(threshold))
        self._cooldown_sec = max(1.0, float(cooldown_sec))
        self._lock = threading.Lock()
        self._consecutive = 0
        self._opened_at: float | None = None

    def record_failure(self) -> bool:
        """Record a 401 and return True only on the transition to open."""

        with self._lock:
            self._consecutive += 1
            if self._consecutive >= self._threshold and self._opened_at is None:
                self._opened_at = time.monotonic()
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._consecutive = 0
            self._opened_at = None

    def allow_request(self) -> bool:
        """Half-open after the cooldown so a fixed token recovers by itself."""

        with self._lock:
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at >= self._cooldown_sec:
                self._opened_at = None
                self._consecutive = 0
                return True
            return False

    @property
    def is_open(self) -> bool:
        """True while requests are suppressed (the cooldown has not elapsed)."""

        with self._lock:
            if self._opened_at is None:
                return False
            return time.monotonic() - self._opened_at < self._cooldown_sec

    def reset(self) -> None:
        with self._lock:
            self._consecutive = 0
            self._opened_at = None


auth_circuit = AuthCircuitBreaker()


def _guard_auth_circuit() -> None:
    if not auth_circuit.allow_request():
        raise AgentGatewayError(_category_message("unauthorized"), category="unauthorized")


# ---------------------------------------------------------------------------
# Client construction
# ---------------------------------------------------------------------------

# Test seam: ``httpx.MockTransport`` installed here is used by every gateway
# call that does not receive an explicit ``transport=``.  Production leaves it
# None.  This is a transport seam only - it is not a chat/LLM hook and never
# changes pipeline execution mode.
_default_transport: httpx.BaseTransport | None = None


def set_default_transport(transport: httpx.BaseTransport | None) -> None:
    """Install (or clear) the process-wide mock transport used by tests."""

    global _default_transport
    _default_transport = transport


def default_transport() -> httpx.BaseTransport | None:
    return _default_transport


def _create_client(
    url: str,
    *,
    timeout: httpx.Timeout | float,
    transport: httpx.BaseTransport | None,
    verify: bool = True,
) -> httpx.Client:
    """Build a sync httpx client with explicit environment proxy routing."""

    owned_transport: httpx.BaseTransport | None = None
    try:
        if transport is None:
            # Each call targets one absolute request URL; an explicit transport
            # avoids httpx's broken NO_PROXY mounts without disabling TLS env.
            proxy = None if not verify else select_environment_proxy(url)
            owned_transport = httpx.HTTPTransport(
                proxy=proxy, verify=verify, trust_env=verify
            )
            transport = owned_transport
        return httpx.Client(
            timeout=timeout, transport=transport, verify=verify, trust_env=verify
        )
    except (httpx.InvalidURL, httpx.HTTPError, ImportError, ValueError, OSError) as exc:
        if owned_transport is not None:
            try:
                owned_transport.close()
            except Exception:  # pragma: no cover - cleanup must not mask the error
                pass
        raise _http_client_error(exc) from None


# ---------------------------------------------------------------------------
# Response envelope
# ---------------------------------------------------------------------------


def _decode_json_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (ValueError, TypeError, json.JSONDecodeError):
        # Never interpolate the body: it may contain paths or provider text.
        raise AgentGatewayError(
            _category_message("bad_response", response.status_code),
            category="bad_response",
            http_status=response.status_code,
        ) from None


def _error_from_response(response: httpx.Response) -> AgentGatewayError:
    """Map a non-2xx response onto a sanitized error (status code only)."""

    status = int(response.status_code)
    category = _STATUS_CATEGORY.get(status)
    if category is None:
        category = "http_error" if status >= 500 else "bad_response"
    if status == 401 and auth_circuit.record_failure():
        logger.warning("DSH 连续鉴权失败，已临时熔断后续 agent 调用。")
    return AgentGatewayError(
        _category_message(category, status),
        category=category,
        http_status=status,
        retryable=status in _RETRYABLE_STATUS,
    )


def _unwrap_envelope(response: httpx.Response) -> Any:
    """Unwrap ``{ok, data, timestamp}`` (and ``{ok:false, error}``) payloads."""

    payload = _decode_json_body(response)
    if isinstance(payload, Mapping):
        if payload.get("ok") is False:
            raise _error_from_response(response)
        if "ok" in payload and "data" in payload:
            return payload.get("data")
    return payload



# ---------------------------------------------------------------------------
# Normalized downstream events + turn statistics
# ---------------------------------------------------------------------------

# Kinds the gateway may hand to its caller.  reasoning is surfaced as a
# dedicated downstream kind because the user approved showing the thinking
# process (m01118, "全量折叠"); it is never mixed into the answer delta.
# tool_call is an opaque turn boundary: its text is either "" or a fixed
# whitelisted notice, so real tool names (run_code, skill, ...) still delimit
# commentary from the final answer without leaking arguments or results.
# "ping" is a transport heartbeat used only to reset the caller's stall
# watchdog; it must never be forwarded to a browser.
AgentEventKind = Literal[
    "connected",
    "delta",
    "reasoning",
    "notice",
    "tool_call",
    "completed",
    "failed",
    "ping",
]


@dataclass(frozen=True)
class AgentEvent:
    """One sanitized, filtered event for the agent runner to consume."""

    kind: AgentEventKind
    text: str = ""
    session_id: str = ""
    reason: str = ""
    category: str = ""
    seq: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in ("", 0)}


@dataclass
class DshTurnStats:
    """Counts only.  Holds no reasoning/tool text, ever (bounded side channels)."""

    connected_frames: int = 0
    delta_frames: int = 0
    delta_chars: int = 0
    reasoning_frames: int = 0
    tool_call_frames: int = 0
    tool_result_frames: int = 0
    usage_frames: int = 0
    ping_frames: int = 0
    error_frames: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class SessionHandle:
    """Result of ensure_session: the ids the caller persists on the conversation."""

    session_id: str
    workspace_id: str
    cwd: str


# Anonymized liveness notices for long turns (the first token can take 5-8
# minutes while a model loads, and pure heartbeats look frozen in the UI).
# Lead-approved constraints: fixed literal copy only, zero dynamic content —
# no tool name, no arguments, no file path, no session id, no DSH text — and
# generic progress wording without the word "tool".  Keyed off the structured
# tool NAME; arguments are never read or forwarded.
_TOOL_NOTICE_WHITELIST: dict[str, str] = {
    "read": "正在查阅资料…",
    "grep": "正在查阅资料…",
    "glob": "正在查阅资料…",
    "ls": "正在查阅资料…",
    "web_search": "正在查阅资料…",
    "web_fetch": "正在查阅资料…",
    "bash": "正在处理…",
    "shell": "正在处理…",
    "edit": "正在处理…",
    "write": "正在处理…",
}

_MCP_KNOWLEDGE_TOOL_SUFFIXES = (
    "__search_knowledge",
    "__read_document",
    "__wiki_search",
    "__wiki_read_evidence",
)


def _tool_notice_for(tool_name: str) -> str:
    notice = _TOOL_NOTICE_WHITELIST.get(tool_name)
    if notice:
        return notice
    if tool_name.startswith("mcp__") and tool_name.endswith(_MCP_KNOWLEDGE_TOOL_SUFFIXES):
        return "正在查阅知识库…"
    return ""

_TURN_CANCEL = frozenset({"cancelled", "canceled", "cancel", "aborted", "abort", "interrupted"})
_TURN_ERROR = frozenset({"error", "failed", "failure", "timeout"})


# ---------------------------------------------------------------------------
# Hand-written SSE parsing (no external SSE dependency)
# ---------------------------------------------------------------------------


def _safe_json(data: str) -> Any:
    """Parse a data payload; return None when it is not JSON (e.g. literal [DONE])."""

    text = (data or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _iter_raw_sse(response: httpx.Response, stats: DshTurnStats) -> Iterator[tuple[str, str]]:
    """Yield (event_name, data) pairs, consuming comment/ping frames.

    Framing is implemented by hand over httpx's byte-line iterator: an empty
    line dispatches the accumulated event, a leading colon is a comment frame
    (DSH sends ": ping" every 15s) which we count and drop, and "event:"/"data:"
    fields accumulate.  id:/retry: fields are ignored because the CaseGen SSE
    contract carries its own sequence numbering.
    """

    event_name = ""
    data_lines: list[str] = []
    for raw_line in response.iter_lines():
        line = (raw_line if isinstance(raw_line, str) else str(raw_line)).rstrip("\r\n")
        if line == "":
            if event_name or data_lines:
                yield event_name, "\n".join(data_lines)
            event_name = ""
            data_lines = []
            continue
        if line.startswith(":"):
            # DSH sends ": ping" every 15s.  The comment body is dropped, but
            # the frame is surfaced as a liveness signal so the runner's stall
            # watchdog can tell "model is thinking" from "socket is dead".
            stats.ping_frames += 1
            yield "ping", ""
            continue
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            # Strip the single optional leading space per the SSE spec.
            value = line[len("data:"):]
            data_lines.append(value[1:] if value.startswith(" ") else value)
        # Any other field (id:, retry:) is intentionally ignored.
    if event_name or data_lines:
        yield event_name, "\n".join(data_lines)


def _turn_reason_kind(payload: Any) -> str:
    if isinstance(payload, Mapping):
        reason = payload.get("reason")
        if isinstance(reason, Mapping):
            return str(reason.get("kind") or "").strip().lower()
        if isinstance(reason, str):
            return reason.strip().lower()
    return ""


def _iter_prompt_events(
    response: httpx.Response,
    *,
    stats: DshTurnStats,
    session_id: str,
    should_stop: Optional[Any] = None,
    transport: Optional[httpx.BaseTransport] = None,
    on_tool_event: Optional[Any] = None,
) -> Iterator[AgentEvent]:
    """Filter raw DSH frames into sanitized downstream AgentEvents.

    reasoning is forwarded as a dedicated reasoning event (user-approved
    "思考过程" display) and still counted.  tool_result is dropped silently
    (count only).  every tool_call is emitted as a tool_call boundary; its
    text is a fixed anonymized notice when the name is whitelisted, else ""
    (arguments are never read or forwarded).  usage is counted
    (tokens) and never forwarded.  delta becomes a downstream delta;
    turn_end/done become completed/failed; error becomes a sanitized failed
    event.
    """

    terminal_seen = False
    for name, data in _iter_raw_sse(response, stats):
        if should_stop is not None and should_stop():
            # Cooperative cancel: ask DSH to stop, then end the iteration.  The
            # runner emits the terminal frame so the browser never hangs.
            try:
                cancel(session_id, transport=transport)
            except AgentGatewayError:
                pass
            return
        event = (name or "").strip().lower()
        if event == "connected":
            stats.connected_frames += 1
            payload = _safe_json(data)
            sid = ""
            if isinstance(payload, Mapping):
                sid = str(payload.get("sessionId") or payload.get("session_id") or "")
            yield AgentEvent(kind="connected", session_id=sid or session_id)
            continue
        if event == "delta":
            payload = _safe_json(data)
            chunk = ""
            seq = 0
            if isinstance(payload, Mapping):
                raw = payload.get("delta")
                chunk = raw if isinstance(raw, str) else ""
                seq = int(payload.get("seq") or 0) if str(payload.get("seq", "")).isdigit() else 0
            elif isinstance(payload, str):
                chunk = payload
            stats.delta_frames += 1
            stats.delta_chars += len(chunk)
            if chunk:
                yield AgentEvent(kind="delta", text=chunk, seq=seq)
            continue
        if event == "reasoning":
            # User-approved thinking-process display: forward the chunk as a
            # dedicated reasoning event.  Real DSH frames use {"delta", "seq"};
            # the older {"text"} shape is kept for test/back-compat.
            stats.reasoning_frames += 1
            payload = _safe_json(data)
            chunk = ""
            seq = 0
            if isinstance(payload, Mapping):
                raw = payload.get("delta")
                if not isinstance(raw, str):
                    raw = payload.get("text")
                chunk = raw if isinstance(raw, str) else ""
                seq = (
                    int(payload.get("seq") or 0)
                    if str(payload.get("seq", "")).isdigit()
                    else 0
                )
            elif isinstance(payload, str):
                chunk = payload
            if chunk:
                yield AgentEvent(kind="reasoning", text=chunk, seq=seq)
            continue
        if event == "tool_call":
            stats.tool_call_frames += 1
            payload = _safe_json(data)
            tool_name = ""
            raw_name = ""
            tool_id = ""
            tool_args: Any = None
            if isinstance(payload, Mapping):
                raw_name = str(payload.get("name") or "").strip()
                tool_name = raw_name.lower()
                tool_id = str(payload.get("id") or payload.get("callId") or "").strip()
                tool_args = payload.get("arguments")
            if on_tool_event is not None:
                on_tool_event(
                    {
                        "kind": "tool_call",
                        "id": tool_id,
                        "name": raw_name,
                        "arguments": tool_args,
                    }
                )
            # Every tool call is a turn boundary, even for names outside the
            # whitelist (run_code, skill, session_search, ...).  The runner
            # uses it to fold preceding commentary into the thinking process;
            # only the fixed whitelist copy is ever attached as text.
            notice = _tool_notice_for(tool_name)
            yield AgentEvent(kind="tool_call", text=notice)
            continue
        if event == "tool_result":
            stats.tool_result_frames += 1
            if on_tool_event is not None:
                payload = _safe_json(data)
                if isinstance(payload, Mapping):
                    on_tool_event(
                        {
                            "kind": "tool_result",
                            "id": str(payload.get("id") or payload.get("toolCallId") or "").strip(),
                            "name": str(payload.get("name") or "").strip(),
                            "result": payload.get("result"),
                            "is_error": bool(payload.get("isError") or payload.get("is_error")),
                        }
                    )
                else:
                    on_tool_event(
                        {
                            "kind": "tool_result",
                            "id": "",
                            "name": "",
                            "result": payload,
                            "is_error": False,
                        }
                    )
            continue
        if event == "usage":
            stats.usage_frames += 1
            payload = _safe_json(data)
            usage = payload.get("usage") if isinstance(payload, Mapping) else None
            if isinstance(usage, Mapping):
                stats.input_tokens += int(usage.get("inputTokens") or 0)
                stats.output_tokens += int(usage.get("outputTokens") or 0)
                stats.total_tokens += int(usage.get("totalTokens") or 0)
            continue
        if event == "turn_end":
            kind = _turn_reason_kind(_safe_json(data))
            if kind in _TURN_CANCEL:
                terminal_seen = True
                yield AgentEvent(kind="failed", reason=kind, category="cancelled",
                                 text=_category_message("cancelled"))
                return
            if kind in _TURN_ERROR:
                terminal_seen = True
                yield AgentEvent(kind="failed", reason=kind, category="stream_error",
                                 text=_category_message("stream_error"))
                return
            terminal_seen = True
            yield AgentEvent(kind="completed", reason=kind or "completed")
            return
        if event == "done":
            # data is the literal [DONE]; treat as clean end-of-stream.
            if not terminal_seen:
                terminal_seen = True
                yield AgentEvent(kind="completed", reason="done")
            return
        if event == "error":
            stats.error_frames += 1
            terminal_seen = True
            # The DSH error text is untrusted; never forward it.  The runner may
            # override the category to "cancelled" when it requested the stop.
            yield AgentEvent(kind="failed", category="stream_error",
                             text=_category_message("stream_error"))
            return
        if event == "ping":
            yield AgentEvent(kind="ping")
            continue
        # Unknown frame types are ignored (counted as neither process nor text).
    if not terminal_seen:
        # A clean TCP EOF without turn_end/done is not an application-level
        # completion signal (mirrors llm.py stream_incomplete handling).
        yield AgentEvent(kind="failed", category="stream_error",
                         text=_category_message("stream_error"))


# ---------------------------------------------------------------------------
# Gateway facade
# ---------------------------------------------------------------------------


# Per-call runtime override (populated by AgentConfig resolver; thread/async safe).
_runtime_override: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "dsh_runtime_override", default=None
)


@contextmanager
def override_runtime_config(
    *,
    base_url: Optional[str] = None,
    api_token: Optional[str] = None,
    first_token_timeout_sec: Optional[int] = None,
) -> Iterator[None]:
    """Temporarily override DSH connection parameters within the current thread/task."""
    token = _runtime_override.set(
        {
            "base_url": (base_url or "").strip().rstrip("/") or None,
            "api_token": (api_token or "").strip() or None,
            "first_token_timeout_sec": (
                int(first_token_timeout_sec) if first_token_timeout_sec else None
            ),
        }
    )
    try:
        yield
    finally:
        _runtime_override.reset(token)


def _auth_headers() -> dict[str, str]:
    """Injection point for a future DSH build with authEnabled=true.

    An empty token means no Authorization header at all.  The token value is
    never logged and never interpolated into an error message.
    """

    headers = {"Accept": "application/json"}
    override = _runtime_override.get() or {}
    token = (override.get("api_token") or getattr(config, "DSH_API_TOKEN", "") or "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _stream_headers() -> dict[str, str]:
    headers = _auth_headers()
    headers["Accept"] = "text/event-stream"
    return headers


_REQUEST_DEADLINE: ContextVar[float | None] = ContextVar("dsh_request_deadline", default=None)


@contextmanager
def request_deadline(deadline: float):
    """Bound calls in this worker without changing chat workers' timeouts."""
    token = _REQUEST_DEADLINE.set(deadline)
    try:
        yield
    finally:
        _REQUEST_DEADLINE.reset(token)


def _request_timeout() -> httpx.Timeout:
    # The first token can take 5-8 minutes while DSH loads a model, so the read
    # timeout must stay far above the LLM defaults.  Connect stays short.
    override = _runtime_override.get() or {}
    read = float(
        override.get("first_token_timeout_sec")
        or getattr(config, "AGENT_FIRST_TOKEN_TIMEOUT_SEC", 600)
    )
    deadline = _REQUEST_DEADLINE.get()
    remaining = max(0.01, deadline - time.monotonic()) if deadline is not None else float("inf")
    return httpx.Timeout(
        connect=min(10.0, remaining), read=min(max(30.0, read), remaining),
        write=min(30.0, remaining), pool=min(30.0, remaining),
    )


def _url(path: str) -> str:
    override = _runtime_override.get() or {}
    base = (override.get("base_url") or getattr(config, "DSH_BASE_URL", "") or "").rstrip("/")
    if not base:
        raise AgentGatewayError(_category_message("configuration"), category="configuration")
    return base + "/" + path.lstrip("/")


def conversation_workspace_dir(conversation_id: str) -> Path:
    """Resolve and guard the per-conversation workspace directory.

    The directory must stay strictly under the configured workspace root.  The
    id is our own uuid, so this is defense in depth: no caller-derived string
    may escape the root, and the root is a sibling of data/meta (which holds
    plaintext model API keys) rather than a parent of it.
    """

    conv_id = str(conversation_id or "").strip()
    if not conv_id:
        raise AgentGatewayError(_category_message("bad_response"), category="bad_response")
    root = Path(config.agent_workspace_root()).resolve()
    target = (root / conv_id).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise AgentGatewayError(
            _category_message("configuration"), category="configuration"
        ) from None
    return target


def ensure_workspace_dir(conversation_id: str) -> Path:
    """Create the conversation workspace directory and return its path."""

    target = conversation_workspace_dir(conversation_id)
    target.mkdir(parents=True, exist_ok=True)
    return target


def project_workspace_dir(project_id: Union[str, int]) -> Path:
    """Resolve and guard the per-project shared workspace directory.

    The directory must stay strictly under the configured workspace root.
    Directory format: 'project-{id}' (e.g. 'project-1').
    """

    raw = str(project_id or "").strip()
    if not raw:
        raise AgentGatewayError(_category_message("bad_response"), category="bad_response")
    root = Path(config.agent_workspace_root()).resolve()
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise AgentGatewayError(
            _category_message("configuration"), category="configuration"
        ) from None
    dir_name = f"project-{raw}" if not raw.startswith("project-") else raw
    target = (root / dir_name).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise AgentGatewayError(
            _category_message("configuration"), category="configuration"
        ) from None
    return target


def ensure_project_workspace_dir(project_id: Union[str, int]) -> Path:
    """Create the project workspace directory and return its path."""

    target = project_workspace_dir(project_id)
    target.mkdir(parents=True, exist_ok=True)
    return target


# Conservative fallback for values written by the old UI, which prefixed a
# DSH provider/model with the *local* /api/models row name (e.g.
# DEEPSEEK/group/deepseek-flash).  Evidence: GET /api/v1/models returns
# {provider: magpie, id: group/deepseek-flash}, and the local models table has
# name=DEEPSEEK, model_name=group/deepseek-flash.  This map is deliberately
# tiny: unknown hand-typed values are left untouched, never guessed.
LEGACY_MODEL_PROVIDER_ALIASES: dict[str, str] = {
    "group/deepseek-flash": "magpie",
}

# Refreshed whenever ``list_models`` succeeds, so runtime normalization is
# data-driven from the DSH catalog instead of a hardcoded provider list.
_DSH_MODEL_PROVIDERS: set[str] = set()
_DSH_MODEL_IDS: dict[str, str] = {}  # model id -> provider
_DSH_MODELS_LOCK = threading.Lock()


def _index_models(data: Any) -> None:
    """Refresh the provider/id index from a DSH /models payload (best effort)."""

    models = data.get("models") if isinstance(data, Mapping) else None
    if not isinstance(models, list):
        return
    providers: set[str] = set()
    ids: dict[str, str] = {}
    for item in models:
        if not isinstance(item, Mapping):
            continue
        provider = str(item.get("provider") or "").strip()
        model_id = str(item.get("id") or "").strip()
        if provider:
            providers.add(provider)
        if provider and model_id:
            ids[model_id] = provider
    if not providers and not ids:
        return
    with _DSH_MODELS_LOCK:
        if providers:
            _DSH_MODEL_PROVIDERS.update(providers)
        if ids:
            _DSH_MODEL_IDS.update(ids)


def _known_provider(provider: str) -> bool:
    with _DSH_MODELS_LOCK:
        return provider in _DSH_MODEL_PROVIDERS


def _provider_for_model_id(model_id: str) -> str:
    with _DSH_MODELS_LOCK:
        return _DSH_MODEL_IDS.get(model_id, "")


def normalize_agent_model(model: Optional[str]) -> str:
    """Return a DSH-legal ``provider/model`` value for a stored model string.

    The old UI built ``<local model name>/<provider-model id>`` (three
    segments).  DSH needs ``<provider>/<model id>`` where the model id may
    itself contain slashes.  Rules:

    - a two-segment value is already provider/model and is kept verbatim
      (e.g. ``deepseek-official/deepseek-flash``);
    - for three or more segments, if the first segment is a known DSH provider
      the value is already legal (e.g. ``magpie/group/deepseek-flash``);
    - otherwise the bogus first segment is dropped and the remaining id is
      looked up in the DSH catalog (or the conservative legacy alias map) to
      recover the real provider;
    - anything unrecognised is returned unchanged so hand-typed values are
      never silently rewritten.
    """

    text = (model or "").strip()
    if not text or "/" not in text:
        return text
    parts = [part.strip() for part in text.split("/")]
    if len(parts) < 3:
        return text
    first, rest = parts[0], "/".join(parts[1:])
    if not first or _known_provider(first):
        return text
    provider = _provider_for_model_id(rest) or LEGACY_MODEL_PROVIDER_ALIASES.get(rest, "")
    if not provider:
        return text
    return f"{provider}/{rest}"


def _split_model(model: Optional[str]) -> tuple[str, str]:
    """Split a normalized 'provider/model' string into (provider, model).

    ``model`` ids may legitimately contain slashes (``group/deepseek-flash``),
    so only the FIRST slash separates the provider.  Legacy three-segment
    values are normalized before splitting so a stale local model name never
    becomes a bogus DSH provider and silently falls back to the default model.
    """

    text = normalize_agent_model(model)
    if not text:
        return "", ""
    if "/" in text:
        provider, _, name = text.partition("/")
        return provider.strip(), name.strip()
    return "", text


def _extract_id(data: Any, keys: tuple[str, ...]) -> str:
    if isinstance(data, Mapping):
        for key in keys:
            value = data.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
        return ""
    if isinstance(data, (str, int)) and str(data).strip():
        return str(data).strip()
    return ""


class DshAgentGateway:
    """Thin sync wrapper over the DSH session plane.

    Every method accepts an optional transport so tests can install an
    httpx.MockTransport without touching the network.  No database access
    happens here; the caller persists whatever this returns.
    """

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Mapping[str, Any]] = None,
        content: bytes | None = None,
        params: Optional[Mapping[str, str]] = None,
        timeout: Optional[httpx.Timeout] = None,
        headers: Optional[Mapping[str, str]] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> Any:
        _guard_auth_circuit()
        url = _url(path)
        client_transport = transport if transport is not None else _default_transport
        effective_url, effective_headers, extensions, verify_tls = prepare_loopback_request(
            url,
            headers or _auth_headers(),
            using_custom_transport=(client_transport is not None),
        )
        max_attempts = 1 + max(0, int(_WAKEUP_MAX_RETRIES))
        response: Optional[httpx.Response] = None
        for attempt in range(max_attempts):
            try:
                with _create_client(
                    effective_url,
                    timeout=timeout or _request_timeout(),
                    transport=client_transport,
                    verify=verify_tls,
                ) as client:
                    response = client.request(
                        method,
                        effective_url,
                        json=dict(json_body) if json_body is not None else None,
                        content=content,
                        params=params,
                        headers=effective_headers,
                        extensions=extensions or None,
                    )
            except httpx.TimeoutException:
                logger.warning("DSH 请求超时。")
                raise AgentGatewayError(
                    _category_message("timeout"), category="timeout", retryable=True
                ) from None
            except httpx.HTTPError:
                logger.warning("DSH 请求发生传输层错误。")
                raise AgentGatewayError(
                    _category_message("network_error"), category="network_error", retryable=True
                ) from None
            if (
                response.status_code in _WAKEUP_RETRY_STATUS
                and attempt < max_attempts - 1
            ):
                delay = max(0.0, float(_WAKEUP_INITIAL_BACKOFF_SEC)) * (2 ** attempt)
                deadline = _REQUEST_DEADLINE.get()
                if deadline is not None and time.monotonic() + delay >= deadline:
                    break
                if delay > 0:
                    time.sleep(delay)
                continue
            break
        assert response is not None
        if response.status_code >= 400:
            raise _error_from_response(response)
        auth_circuit.record_success()
        return _unwrap_envelope(response)

    def list_models(
        self,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> Any:
        """GET /models -> DSH catalog (``defaultModel`` + ``models`` array).

        Returns the raw ``data`` payload; no model list is hardcoded here.
        A successful call also refreshes the provider/id index used by
        ``normalize_agent_model`` so legacy three-segment values can be
        resolved against the real catalog.
        """

        data = self._request("GET", "/models", transport=transport)
        _index_models(data)
        return data

    def list_presets(self, *, transport: Optional[httpx.BaseTransport] = None) -> Any:
        return self._request("GET", "/presets", transport=transport)

    def get_session(self, session_id: str, *, transport: Optional[httpx.BaseTransport] = None) -> Any:
        return self._request("GET", "/sessions/" + quote(session_id, safe=""), transport=transport)

    def upload_file(
        self, session_id: str, filename: str, content: bytes,
        *, transport: Optional[httpx.BaseTransport] = None,
    ) -> str:
        """Upload one generated material and return the actual DSH path.

        DSH may rename a duplicate. Never reconstruct a remote filename.
        """
        if not filename or any(c in filename for c in ("/", "\\", "\r", "\n")) or filename in {".", ".."}:
            raise AgentGatewayError(_category_message("configuration"), category="configuration")
        if len(content) > config.MAX_UPLOAD_BYTES:
            raise AgentGatewayError(_category_message("configuration"), category="configuration")
        data = self._request(
            "POST", "/sessions/" + quote(session_id, safe="") + "/files",
            content=content, params={"filename": filename},
            headers={**_auth_headers(), "Content-Type": "application/octet-stream"},
            transport=transport,
        )
        files = data.get("files") if isinstance(data, Mapping) else None
        if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], Mapping):
            raise AgentGatewayError(_category_message("bad_response"), category="bad_response")
        path = files[0].get("path")
        if not isinstance(path, str) or not path.strip() or any(c in path for c in ("\r", "\n", "\0")):
            raise AgentGatewayError(_category_message("bad_response"), category="bad_response")
        return path

    def create_workspace(
        self,
        path: str,
        *,
        title: str = "",
        transport: Optional[httpx.BaseTransport] = None,
    ) -> str:
        """POST /workspaces -> workspace id."""

        payload: dict[str, Any] = {"path": str(path)}
        if title:
            payload["title"] = str(title)[:200]
        data = self._request("POST", "/workspaces", json_body=payload, transport=transport)
        workspace_id = _extract_id(data, ("id", "workspaceId", "workspace_id"))
        if not workspace_id:
            raise AgentGatewayError(
                _category_message("bad_response"), category="bad_response"
            )
        return workspace_id

    def create_session(
        self,
        *,
        workspace_id: str,
        title: str = "",
        model: Optional[str] = None,
        agent_preset: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> str:
        """POST /sessions with optional model, preset and reasoning effort."""

        payload: dict[str, Any] = {"workspaceId": str(workspace_id)}
        if title:
            payload["title"] = str(title)[:200]
        provider, model_name = _split_model(model)
        if provider:
            payload["provider"] = provider
        if model_name:
            payload["model"] = model_name
        if agent_preset:
            payload["agentPreset"] = str(agent_preset)
        if reasoning_effort:
            payload["reasoningEffort"] = str(reasoning_effort)
        data = self._request("POST", "/sessions", json_body=payload, transport=transport)
        session_id = _extract_id(data, ("sessionId", "session_id", "id"))
        if not session_id:
            raise AgentGatewayError(
                _category_message("bad_response"), category="bad_response"
            )
        return session_id

    def set_permission(
        self,
        session_id: str,
        preset: str = "workspace-write",
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        """PUT /sessions/:id/permission.  A failure here is fatal for callers."""

        self._request(
            "PUT",
            "/sessions/" + quote(str(session_id), safe="") + "/permission",
            json_body={"preset": str(preset)},
            transport=transport,
        )

    def update_session_model(
        self,
        session_id: str,
        model: Optional[str],
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> bool:
        """PUT /sessions/:id {provider?, model} to switch model on an existing session.

        The current DSH session plane exposes only DELETE/GET/PUT for
        ``/sessions/{id}`` (see GET /openapi.json).  An earlier spec revision
        documented PATCH, but a PATCH now returns 404 NOT_FOUND.  The request
        body is unchanged; both caller paths (conversation PATCH and the
        per-turn switch) rely on the bool result, so a failure is never
        swallowed.
        """

        text_id = str(session_id or "").strip()
        if not text_id:
            return False
        provider, model_name = _split_model(model)
        payload: dict[str, Any] = {"model": model_name}
        if provider:
            payload["provider"] = provider
        try:
            self._request(
                "PUT",
                "/sessions/" + quote(text_id, safe=""),
                json_body=payload,
                transport=transport,
            )
        except AgentGatewayError as exc:
            # Only fixed primitives: no response body, URL or credential.
            # method/status/category are enough to spot another upstream drift.
            logger.warning(
                "DSH 会话模型更新失败：method=PUT status=%s category=%s",
                getattr(exc, "http_status", None),
                getattr(exc, "category", "unknown"),
            )
            return False
        return True

    def ensure_session(
        self,
        *,
        conversation_id: str,
        project_id: Optional[Union[str, int]] = None,
        workspace_dir: Optional[Union[str, Path]] = None,
        title: str = "",
        model: Optional[str] = None,
        workspace_id: Optional[str] = None,
        agent_preset: Optional[str] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> SessionHandle:
        """Three-step session provisioning with workspace reuse and fallback.

        Supports per-project shared workspace directory and workspace reuse.
        If an existing workspace_id fails with not_found (404), it falls back
        to creating a new workspace under the resolved workspace directory.
        """

        if workspace_dir:
            resolved_workspace_dir = Path(workspace_dir).resolve()
            root = Path(config.agent_workspace_root()).resolve()
            try:
                resolved_workspace_dir.relative_to(root)
            except ValueError:
                raise AgentGatewayError(
                    _category_message("configuration"), category="configuration"
                ) from None
            resolved_workspace_dir.mkdir(parents=True, exist_ok=True)
        elif project_id is not None and str(project_id).strip():
            resolved_workspace_dir = ensure_project_workspace_dir(project_id)
        else:
            resolved_workspace_dir = ensure_workspace_dir(conversation_id)

        resolved_workspace_id = (workspace_id or "").strip()
        session_id = None

        if resolved_workspace_id:
            try:
                session_id = self.create_session(
                    workspace_id=resolved_workspace_id,
                    title=title,
                    model=model,
                    agent_preset=agent_preset,
                    transport=transport,
                )
            except AgentGatewayError as exc:
                if exc.category == "not_found" or getattr(exc, "http_status", None) == 404:
                    logger.warning(
                        "已存在的 DSH 工作区 %s 失效/404，自动重新创建降级自愈",
                        resolved_workspace_id,
                    )
                    resolved_workspace_id = ""
                else:
                    raise

        if not resolved_workspace_id:
            ws_title = (
                f"casegen-project-{project_id}"
                if project_id is not None and str(project_id).strip()
                else (title or ("casegen-" + str(conversation_id)[:8]))
            )
            resolved_workspace_id = self.create_workspace(
                str(resolved_workspace_dir),
                title=ws_title,
                transport=transport,
            )
            session_id = self.create_session(
                workspace_id=resolved_workspace_id,
                title=title,
                model=model,
                agent_preset=agent_preset,
                transport=transport,
            )

        try:
            self.set_permission(session_id, "workspace-write", transport=transport)
        except AgentGatewayError:
            logger.warning("DSH 会话权限压降失败，终止会话创建。")
            raise AgentGatewayError(
                _category_message("permission_denied"), category="permission_denied"
            ) from None
        return SessionHandle(
            session_id=session_id,
            workspace_id=resolved_workspace_id,
            cwd=str(resolved_workspace_dir),
        )

    def stream_prompt(
        self,
        session_id: str,
        prompt: str,
        *,
        model: Optional[str] = None,
        should_stop: Optional[Any] = None,
        stats: Optional[DshTurnStats] = None,
        transport: Optional[httpx.BaseTransport] = None,
        on_tool_event: Optional[Any] = None,
    ) -> Iterator[AgentEvent]:
        """POST /sessions/:id/prompt-stream and yield sanitized AgentEvents.

        NEVER auto-retries: repeating a prompt-stream call re-runs the whole
        agent turn, so a transport failure surfaces exactly once and the caller
        decides.  should_stop is polled between frames for cooperative cancel.
        """

        _guard_auth_circuit()
        url = _url("/sessions/" + quote(str(session_id), safe="") + "/prompt-stream")
        turn_stats = stats if stats is not None else DshTurnStats()
        client_transport = transport if transport is not None else _default_transport
        effective_url, effective_headers, extensions, verify_tls = prepare_loopback_request(
            url,
            _stream_headers(),
            using_custom_transport=(client_transport is not None),
        )
        try:
            with _create_client(
                effective_url,
                timeout=_request_timeout(),
                transport=client_transport,
                verify=verify_tls,
            ) as client:
                prompt_body: dict[str, Any] = {"prompt": str(prompt), "mode": "normal"}
                provider, model_name = _split_model(model)
                if provider:
                    prompt_body["provider"] = provider
                if model_name:
                    prompt_body["model"] = model_name
                with client.stream(
                    "POST",
                    effective_url,
                    json=prompt_body,
                    headers=effective_headers,
                    extensions=extensions or None,
                ) as response:
                    if response.status_code >= 400:
                        response.read()
                        raise _error_from_response(response)
                    auth_circuit.record_success()
                    yield from _iter_prompt_events(
                        response,
                        stats=turn_stats,
                        session_id=str(session_id),
                        should_stop=should_stop,
                        transport=transport,
                        on_tool_event=on_tool_event,
                    )
        except AgentGatewayError:
            raise
        except httpx.TimeoutException:
            logger.warning("DSH 流式响应超时。")
            yield AgentEvent(
                kind="failed", category="timeout", text=_category_message("timeout")
            )
        except httpx.HTTPError:
            logger.warning("DSH 流式响应发生传输层错误。")
            yield AgentEvent(
                kind="failed", category="stream_error", text=_category_message("stream_error")
            )

    def prompt_sync(
        self,
        session_id: str,
        prompt: str,
        *,
        timeout_ms: Optional[int] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> dict[str, Any]:
        """POST /sessions/:id/prompt -> {'content', 'tool_calls_count'}.

        Synchronous helper: only the final content is returned, never tool or
        reasoning payloads.
        """

        body: dict[str, Any] = {"prompt": str(prompt)}
        if timeout_ms is not None:
            body["timeout_ms"] = int(timeout_ms)
        data = self._request(
            "POST",
            "/sessions/" + quote(str(session_id), safe="") + "/prompt",
            json_body=body,
            transport=transport,
        )
        content = ""
        tool_calls_count = 0
        if isinstance(data, Mapping):
            raw = data.get("content")
            content = raw if isinstance(raw, str) else ""
            calls = data.get("toolCalls")
            if isinstance(calls, list):
                tool_calls_count = len(calls)
        elif isinstance(data, str):
            content = data
        return {"content": content, "tool_calls_count": tool_calls_count}

    def cancel(
        self,
        session_id: str,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> bool:
        """POST /sessions/:id/cancel.  Returns True on a clean 2xx response."""

        self._request(
            "POST",
            "/sessions/" + quote(str(session_id), safe="") + "/cancel",
            json_body={},
            transport=transport,
        )
        return True

    def delete_session(
        self,
        session_id: str,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> bool:
        """DELETE /sessions/:id - best-effort cleanup, never raises."""

        text = str(session_id or "").strip()
        if not text:
            return False
        try:
            self._request(
                "DELETE",
                "/sessions/" + quote(text, safe=""),
                transport=transport,
            )
        except AgentGatewayError as exc:
            logger.warning("DSH 会话清理失败：%s", getattr(exc, "category", "unknown"))
            return False
        return True

    def delete_workspace(
        self,
        workspace_id: str,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> bool:
        """DELETE /workspaces/:id - best-effort cleanup, never raises."""

        text = str(workspace_id or "").strip()
        if not text:
            return False
        try:
            self._request(
                "DELETE",
                "/workspaces/" + quote(text, safe=""),
                transport=transport,
            )
        except AgentGatewayError as exc:
            logger.warning("DSH 工作区清理失败：%s", getattr(exc, "category", "unknown"))
            return False
        return True


# ---------------------------------------------------------------------------
# Concurrency primitives (process-local, mirroring task_locks)
# ---------------------------------------------------------------------------


@dataclass
class _LockEntry:
    lock: threading.RLock = field(default_factory=threading.RLock)
    users: int = 0


class NamedLockPool:
    """Named mutex pool with the TaskLockRegistry eviction discipline.

    Entries are removed when the holder and all waiters leave, so arbitrary
    conversation or project ids cannot grow the pool without bound.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._entries: dict[str, _LockEntry] = {}

    @contextmanager
    def hold(self, name: Any) -> Iterator[None]:
        key = str(name)
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                entry = _LockEntry()
                self._entries[key] = entry
            entry.users += 1
        entry.lock.acquire()
        try:
            yield
        finally:
            entry.lock.release()
            with self._guard:
                entry.users -= 1
                if entry.users == 0 and self._entries.get(key) is entry:
                    self._entries.pop(key, None)

    def size(self) -> int:
        with self._guard:
            return len(self._entries)


ConversationLockRegistry = NamedLockPool


class AgentSemaphore:
    """Global concurrency gate sized by AGENT_MAX_CONCURRENT (read lazily)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._semaphore: Optional[threading.Semaphore] = None
        self._limit = 0

    def _ensure(self) -> threading.Semaphore:
        limit = max(1, int(getattr(config, "AGENT_MAX_CONCURRENT", 4)))
        with self._lock:
            if self._semaphore is None or limit != self._limit:
                self._semaphore = threading.Semaphore(limit)
                self._limit = limit
            return self._semaphore

    @contextmanager
    def acquire(self) -> Iterator[None]:
        semaphore = self._ensure()
        semaphore.acquire()
        try:
            yield
        finally:
            semaphore.release()


conversation_locks = NamedLockPool()
project_locks = NamedLockPool()
agent_semaphore = AgentSemaphore()
gateway = DshAgentGateway()


# Module-level wrappers so callers (and tests) can patch either the singleton
# attribute or the function itself.


def ensure_session(
    *,
    conversation_id: str,
    project_id: Optional[Union[str, int]] = None,
    workspace_dir: Optional[Union[str, Path]] = None,
    title: str = "",
    model: Optional[str] = None,
    workspace_id: Optional[str] = None,
    agent_preset: Optional[str] = None,
    transport: Optional[httpx.BaseTransport] = None,
) -> SessionHandle:
    return gateway.ensure_session(
        conversation_id=conversation_id,
        project_id=project_id,
        workspace_dir=workspace_dir,
        title=title,
        model=model,
        workspace_id=workspace_id,
        agent_preset=agent_preset,
        transport=transport,
    )


def list_models(
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> Any:
    """Module-level wrapper for GET /models (transport injectable in tests)."""

    return gateway.list_models(transport=transport)


def update_session_model(
    session_id: str,
    model: Optional[str],
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> bool:
    return gateway.update_session_model(session_id, model, transport=transport)


def stream_prompt(
    session_id: str,
    prompt: str,
    *,
    model: Optional[str] = None,
    should_stop: Optional[Any] = None,
    stats: Optional[DshTurnStats] = None,
    transport: Optional[httpx.BaseTransport] = None,
    on_tool_event: Optional[Any] = None,
) -> Iterator[AgentEvent]:
    return gateway.stream_prompt(
        session_id,
        prompt,
        model=model,
        should_stop=should_stop,
        stats=stats,
        transport=transport,
        on_tool_event=on_tool_event,
    )


def prompt_sync(
    session_id: str,
    prompt: str,
    *,
    timeout_ms: Optional[int] = None,
    transport: Optional[httpx.BaseTransport] = None,
) -> dict[str, Any]:
    return gateway.prompt_sync(session_id, prompt, timeout_ms=timeout_ms, transport=transport)


def cancel(
    session_id: str,
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> bool:
    return gateway.cancel(session_id, transport=transport)


def delete_session(
    session_id: str,
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> bool:
    return gateway.delete_session(session_id, transport=transport)


def delete_workspace(
    workspace_id: str,
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> bool:
    return gateway.delete_workspace(workspace_id, transport=transport)


def test_connection(
    *,
    base_url: Optional[str] = None,
    api_token: Optional[str] = None,
    transport: Optional[httpx.BaseTransport] = None,
) -> tuple[bool, str]:
    """Verify DSH connectivity by fetching /models under optional config overrides."""
    try:
        with override_runtime_config(
            base_url=base_url,
            api_token=api_token,
            first_token_timeout_sec=30,
        ):
            data = gateway.list_models(transport=transport)
        models = data.get("models") if isinstance(data, Mapping) else None
        count = len(models) if isinstance(models, list) else 0
        default_model = (
            str(data.get("defaultModel") or "").strip() if isinstance(data, Mapping) else ""
        )
        detail = f"连接成功，发现 {count} 个可用模型"
        if default_model:
            detail += f"（默认：{default_model}）"
        return True, detail
    except AgentGatewayError as exc:
        return False, str(exc)


def _probe_error_from_response(response: httpx.Response) -> AgentGatewayError:
    """Map a probe non-2xx response without tripping the global auth circuit breaker."""

    status = int(response.status_code)
    category = _STATUS_CATEGORY.get(status)
    if category is None:
        category = "http_error" if status >= 500 else "bad_response"
    return AgentGatewayError(
        _category_message(category, status),
        category=category,
        http_status=status,
        retryable=status in _RETRYABLE_STATUS,
    )


def _probe_get(
    base_url: str,
    path: str,
    *,
    headers: dict[str, str],
    timeout: httpx.Timeout,
    transport: Optional[httpx.BaseTransport],
) -> Any:
    url = base_url.rstrip("/") + "/" + path.lstrip("/")
    resolved_transport = transport if transport is not None else default_transport()
    with _create_client(url, timeout=timeout, transport=resolved_transport) as client:
        try:
            response = client.request("GET", url, headers=headers)
        except httpx.TimeoutException:
            raise AgentGatewayError(
                _category_message("timeout"), category="timeout", retryable=True
            ) from None
        except httpx.HTTPError:
            raise AgentGatewayError(
                _category_message("network_error"), category="network_error", retryable=True
            ) from None
    if response.status_code >= 400:
        raise _probe_error_from_response(response)
    payload = _decode_json_body(response)
    if isinstance(payload, Mapping):
        if payload.get("ok") is False:
            raise _probe_error_from_response(response)
        if "ok" in payload and "data" in payload:
            return payload.get("data")
    return payload


def _parse_probe_presets(payload: Any) -> list[dict[str, Any]]:
    raw_items: Any = payload
    if isinstance(payload, Mapping):
        raw_items = payload.get("presets", [])
    if not isinstance(raw_items, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid:
            continue
        name = str(item.get("name") or "").strip() or None
        desc = str(item.get("description") or "").strip() or None
        result.append(
            {
                "id": pid,
                "name": name,
                "description": desc,
                "is_default": bool(item.get("isDefault") or item.get("is_default")),
            }
        )
    return result


def _parse_probe_models(payload: Any) -> tuple[list[dict[str, Any]], Optional[str]]:
    default_model: Optional[str] = None
    raw_items: Any = payload
    if isinstance(payload, Mapping):
        dm = payload.get("defaultModel") or payload.get("default_model")
        if isinstance(dm, Mapping):
            provider = str(dm.get("provider") or "").strip()
            model = str(dm.get("model") or dm.get("id") or "").strip()
            if provider and model:
                default_model = f"{provider}/{model}"
            elif model:
                default_model = model
        elif isinstance(dm, str) and dm.strip():
            default_model = dm.strip()
        raw_items = payload.get("models", [])
    if not isinstance(raw_items, list):
        return [], default_model
    models: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        provider = str(item.get("provider") or "").strip() or None
        name = str(item.get("name") or "").strip() or None
        models.append(
            {
                "id": mid,
                "provider": provider,
                "name": name,
                "is_default": bool(item.get("isDefault") or item.get("is_default")),
            }
        )
    return models, default_model


def probe_connection(
    base_url: str,
    api_token: str = "",
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> dict[str, Any]:
    """Probe a candidate DSH endpoint for connectivity, presets, and models.

    Never mutates global config or trips the auth circuit breaker, and never
    interpolates tokens, URLs, or raw upstream response text into messages.
    """

    cleaned_url = (base_url or "").strip().rstrip("/")
    if not cleaned_url:
        return {
            "ok": False,
            "message": _category_message("configuration"),
            "category": "configuration",
            "http_status": None,
            "latency_ms": 0,
            "presets": [],
            "models": [],
            "default_model": None,
        }

    headers = {"Accept": "application/json"}
    token = (api_token or "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    timeout = httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)
    started = time.monotonic()

    try:
        presets_raw = _probe_get(
            cleaned_url, "/presets", headers=headers, timeout=timeout, transport=transport
        )
        presets = _parse_probe_presets(presets_raw)
    except AgentGatewayError as exc:
        return {
            "ok": False,
            "message": str(exc),
            "category": exc.category,
            "http_status": exc.http_status,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "presets": [],
            "models": [],
            "default_model": None,
        }

    models: list[dict[str, Any]] = []
    default_model: Optional[str] = None
    models_warning = False
    try:
        models_raw = _probe_get(
            cleaned_url, "/models", headers=headers, timeout=timeout, transport=transport
        )
        models, default_model = _parse_probe_models(models_raw)
    except AgentGatewayError:
        models_warning = True

    latency_ms = int((time.monotonic() - started) * 1000)
    message = (
        f"连接成功：已发现 {len(presets)} 个预设（模型目录暂不可用）"
        if models_warning
        else f"连接成功：已发现 {len(presets)} 个预设、{len(models)} 个模型"
    )
    return {
        "ok": True,
        "message": message,
        "category": None,
        "http_status": 200,
        "latency_ms": latency_ms,
        "presets": presets,
        "models": models,
        "default_model": default_model,
    }
