"""Genuine authenticated Streamable HTTP MCP client built on the official Python MCP SDK.

Security & architectural guarantees:
- Communicates strictly through the exact /mcp endpoint (ASGI transport or trusted configured
  internal base URL) — never calls commerce services or DB tables directly.
- Never accepts arbitrary user-supplied URLs, Host headers, or model-generated endpoints.
- Scoped strictly to one authenticated user's bearer token per client instance; zero cross-user
  session sharing.
- Zero automatic retries on tool calls (prevents duplicate mutations like double orders).
- Never logs bearer credentials, confirmation IDs, or high-value approval tokens.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import AsyncExitStack, suppress
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.types import ASGIApp

from app.agent.contracts import (
    ToolCallResponse,
    ToolExecutionTrace,
    ToolSchemaSpec,
    redact_sensitive_payload,
    truncate_tool_payload,
)
from app.agent.errors import (
    AgentConfigError,
    McpAuthError,
    McpToolError,
    McpTransportError,
)
from app.core.config import settings
from app.core.logging import sanitize_text

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_trusted_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AgentConfigError("MCP base URL must be an absolute http/https URL.")
    if parsed.username is not None or parsed.password is not None or "*" in parsed.netloc:
        raise AgentConfigError("MCP base URL must not contain credentials or wildcards.")
    if parsed.scheme == "http" and (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS:
        raise AgentConfigError("Non-loopback MCP base URL must use HTTPS.")
    return cleaned


def _extract_http_status(exc: BaseException) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    if hasattr(exc, "exceptions"):
        for sub in exc.exceptions:
            found = _extract_http_status(sub)
            if found is not None:
                return found
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        return _extract_http_status(cause)
    return None


def _summarize_result(data: dict[str, Any] | None) -> dict[str, Any]:
    if not data:
        return {}
    safe = redact_sensitive_payload(data)
    if not isinstance(safe, dict):
        return {}
    summary: dict[str, Any] = {}
    for key in (
        "total",
        "city",
        "is_empty",
        "version",
        "status",
        "order_id",
        "restaurant_id",
        "restaurant_name",
        "eta_minutes",
        "estimated_eta_minutes",
        "effective_budget",
        "remaining_budget",
        "requires_extra_approval",
        "can_cancel",
        "is_terminal",
        "changed",
        "has_more",
    ):
        if key in safe:
            summary[key] = safe[key]
    for list_key in ("restaurants", "items", "timeline"):
        if isinstance(safe.get(list_key), list):
            summary[f"{list_key}_count"] = len(safe[list_key])
    return summary


class McpToolClient:
    """Per-user authenticated Streamable HTTP client targeting the exact /mcp endpoint."""

    def __init__(
        self,
        *,
        bearer_token: str,
        asgi_app: ASGIApp | None = None,
        base_url: str | None = None,
        mcp_path: str | None = None,
        timeout_seconds: float | None = None,
        max_result_chars: int | None = None,
    ) -> None:
        cleaned_token = (bearer_token or "").strip()
        if not cleaned_token:
            raise McpAuthError("A non-empty bearer token is required to initialize MCP client.")
        self._bearer_token = cleaned_token
        self._asgi_app = asgi_app
        self._mcp_path = (mcp_path or settings.mcp_path).rstrip("/") or "/mcp"
        self._timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.mcp_timeout_seconds
        )
        self._max_result_chars = (
            max_result_chars
            if max_result_chars is not None
            else settings.agent_max_tool_result_chars
        )

        if asgi_app is not None:
            # In-process ASGI transport avoids loopback TCP/TLS overhead on Vercel Fluid Compute
            # while traversing the exact /mcp auth, host-security, and JSON-RPC stack.
            resolved_base = _validate_trusted_base_url(base_url or "http://127.0.0.1:8000")
        else:
            configured = base_url if base_url is not None else settings.mcp_internal_base_url
            if not configured:
                raise AgentConfigError(
                    "MCP_INTERNAL_BASE_URL must be configured when not using in-process ASGI mode."
                )
            resolved_base = _validate_trusted_base_url(configured)

        self._base_url = resolved_base
        self._endpoint = f"{resolved_base}{self._mcp_path}"
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._owner_task: asyncio.Task[Any] | None = None
        self._traces: list[ToolExecutionTrace] = []
        self._closed = False

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @property
    def traces(self) -> tuple[ToolExecutionTrace, ...]:
        return tuple(self._traces)

    async def __aenter__(self) -> McpToolClient:
        await self.initialize()
        return self

    async def __aexit__(self, _exc_type, _exc, _tb) -> None:
        await self.aclose()

    def _map_transport_error(self, exc: BaseException) -> McpAuthError | McpTransportError:
        status_code = _extract_http_status(exc)
        if status_code == 401:
            return McpAuthError("MCP server rejected the bearer credential.")
        if status_code == 403:
            return McpTransportError(
                "MCP origin check rejected the request.",
                code="MCP_ORIGIN_REJECTED",
                status_code=403,
            )
        if status_code == 421:
            return McpTransportError(
                "MCP host security check rejected the request.",
                code="MCP_HOST_REJECTED",
                status_code=421,
            )
        safe = sanitize_text(str(exc)).replace(self._bearer_token, "[REDACTED]")
        return McpTransportError(
            f"MCP transport failure ({type(exc).__name__}): {safe}",
            retryable=False,
        )

    async def initialize(self) -> dict[str, Any]:
        """Open a fresh authenticated Streamable HTTP session and negotiate MCP protocol."""
        if self._session is not None:
            raise McpTransportError("MCP client session is already initialized.")
        if self._closed:
            raise McpTransportError("MCP client has already been closed.")

        headers = {"Authorization": f"Bearer {self._bearer_token}"}
        http_kwargs: dict[str, Any] = {
            "headers": headers,
            "follow_redirects": False,
            "trust_env": False,
            "timeout": self._timeout_seconds,
        }
        if self._asgi_app is not None:
            http_kwargs["transport"] = httpx.ASGITransport(app=self._asgi_app)
            http_kwargs["base_url"] = self._base_url

        stack = AsyncExitStack()
        try:
            async with asyncio.timeout(self._timeout_seconds):
                http_client = await stack.enter_async_context(httpx.AsyncClient(**http_kwargs))
                read, write, _get_session_id = await stack.enter_async_context(
                    streamable_http_client(self._endpoint, http_client=http_client)
                )
                session = await stack.enter_async_context(ClientSession(read, write))
                init = await session.initialize()
        except TimeoutError as exc:
            with suppress(BaseException):
                await stack.aclose()
            self._closed = True
            raise McpTransportError(
                "MCP initialization timed out.",
                code="MCP_TIMEOUT",
                status_code=504,
                retryable=False,
            ) from exc
        except asyncio.CancelledError as exc:
            close_exc: BaseException | None = None
            try:
                await stack.aclose()
            except BaseException as inner:
                close_exc = inner
            self._closed = True
            # AnyIO's streamable_http_client TaskGroup cancels the parent cancel scope when the
            # background HTTP request fails (e.g., 401 Unauthorized) and re-raises the real
            # HTTPStatusError/ExceptionGroup during stack.aclose().
            if close_exc is not None and (
                _extract_http_status(close_exc) is not None
                or (
                    "cancel scope" in str(exc) and not isinstance(close_exc, asyncio.CancelledError)
                )
            ):
                raise self._map_transport_error(close_exc) from None
            raise
        except BaseException as exc:
            close_exc: BaseException | None = None
            try:
                await stack.aclose()
            except BaseException as inner:
                close_exc = inner
            self._closed = True
            mapped_source = (
                close_exc
                if close_exc is not None
                and not isinstance(exc, (McpAuthError, McpTransportError))
                and _extract_http_status(exc) is None
                else exc
            )
            if isinstance(mapped_source, (McpAuthError, McpTransportError)):
                raise mapped_source from None
            raise self._map_transport_error(mapped_source) from None

        self._stack = stack
        self._session = session
        self._owner_task = asyncio.current_task()
        return {
            "protocol_version": str(init.protocolVersion),
            "server_name": init.serverInfo.name,
            "has_tools": init.capabilities.tools is not None,
        }

    def _require_session(self) -> ClientSession:
        if self._session is None:
            raise McpTransportError("MCP client is not initialized.")
        return self._session

    async def _unwrap_post_init_error(
        self, exc: BaseException
    ) -> McpAuthError | McpTransportError | None:
        """Close the active stack to unwrap AnyIO task-group HTTP errors (e.g., 401)."""
        if isinstance(exc, asyncio.CancelledError) and "cancel scope" not in str(exc):
            return None
        close_exc: BaseException | None = None
        stack = self._stack
        owner = self._owner_task
        current = asyncio.current_task()
        if stack is not None and (owner is None or owner is current):
            self._stack = None
            self._session = None
            self._owner_task = None
            self._closed = True
            try:
                await stack.aclose()
            except BaseException as inner:
                close_exc = inner
        if isinstance(exc, asyncio.CancelledError):
            if close_exc is not None and not isinstance(close_exc, asyncio.CancelledError):
                return self._map_transport_error(close_exc)
            return None
        mapped_source = (
            close_exc
            if close_exc is not None
            and not isinstance(exc, (McpAuthError, McpTransportError))
            and _extract_http_status(exc) is None
            else exc
        )
        if isinstance(mapped_source, (McpAuthError, McpTransportError)):
            return mapped_source
        return self._map_transport_error(mapped_source)

    async def list_tools(self) -> list[ToolSchemaSpec]:
        """Discover tools and typed input/output schemas from the authenticated /mcp server."""
        session = self._require_session()
        try:
            async with asyncio.timeout(self._timeout_seconds):
                listed = await session.list_tools()
        except TimeoutError as exc:
            raise McpTransportError(
                "MCP tool discovery timed out.",
                code="MCP_TIMEOUT",
                status_code=504,
            ) from exc
        except BaseException as exc:
            mapped = await self._unwrap_post_init_error(exc)
            if mapped is None:
                raise
            raise mapped from None

        specs: list[ToolSchemaSpec] = []
        for tool in listed.tools:
            annotations = getattr(tool, "annotations", None)
            specs.append(
                ToolSchemaSpec(
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=dict(tool.inputSchema or {"type": "object", "properties": {}}),
                    output_schema=dict(tool.outputSchema) if tool.outputSchema else None,
                    read_only_hint=bool(getattr(annotations, "readOnlyHint", False)),
                    destructive_hint=bool(getattr(annotations, "destructiveHint", False)),
                    idempotent_hint=bool(getattr(annotations, "idempotentHint", False)),
                )
            )
        return specs

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        tool_call_id: str | None = None,
        raise_on_error: bool = False,
    ) -> ToolCallResponse:
        """Execute one MCP tool call without automatic retries. Records redacted trace metadata."""
        session = self._require_session()
        call_id = tool_call_id or f"mcp_{uuid.uuid4().hex[:12]}"
        payload_args = dict(arguments or {})
        started = time.perf_counter()

        try:
            async with asyncio.timeout(self._timeout_seconds):
                result = await session.call_tool(name, payload_args)
        except TimeoutError as exc:
            latency_ms = round((time.perf_counter() - started) * 1000)
            self._traces.append(
                ToolExecutionTrace(
                    call_id=call_id,
                    tool_name=name,
                    ok=False,
                    latency_ms=latency_ms,
                    sanitized_args=redact_sensitive_payload(payload_args),
                    error_code="MCP_TIMEOUT",
                    error_message="MCP tool call timed out.",
                )
            )
            raise McpTransportError(
                "MCP tool call timed out; verify state before retrying.",
                code="MCP_TIMEOUT",
                status_code=504,
            ) from exc
        except BaseException as exc:
            mapped = await self._unwrap_post_init_error(exc)
            latency_ms = round((time.perf_counter() - started) * 1000)
            if mapped is None:
                self._traces.append(
                    ToolExecutionTrace(
                        call_id=call_id,
                        tool_name=name,
                        ok=False,
                        latency_ms=latency_ms,
                        sanitized_args=redact_sensitive_payload(payload_args),
                        error_code="MCP_CANCELLED",
                        error_message="MCP tool call was interrupted before completion.",
                    )
                )
                raise
            self._traces.append(
                ToolExecutionTrace(
                    call_id=call_id,
                    tool_name=name,
                    ok=False,
                    latency_ms=latency_ms,
                    sanitized_args=redact_sensitive_payload(payload_args),
                    error_code=mapped.code,
                    error_message=mapped.message,
                )
            )
            raise mapped from None

        latency_ms = round((time.perf_counter() - started) * 1000)
        raw_data: dict[str, Any] | None = None
        if isinstance(result.structuredContent, dict):
            raw_data = dict(result.structuredContent)
        elif result.content:
            first_text = getattr(result.content[0], "text", None)
            if isinstance(first_text, str):
                try:
                    parsed = json.loads(first_text)
                    if isinstance(parsed, dict):
                        raw_data = parsed
                except json.JSONDecodeError:
                    raw_data = {"text": first_text}

        if result.isError:
            err_block = (raw_data or {}).get("error") if isinstance(raw_data, dict) else None
            err_code = (
                str(err_block.get("code"))
                if isinstance(err_block, dict) and err_block.get("code")
                else "TOOL_ERROR"
            )
            err_msg = (
                sanitize_text(str(err_block.get("message")))
                if isinstance(err_block, dict) and err_block.get("message")
                else "Tool call failed."
            )
            err_details = (
                redact_sensitive_payload(err_block.get("details"))
                if isinstance(err_block, dict) and isinstance(err_block.get("details"), dict)
                else None
            )
            self._traces.append(
                ToolExecutionTrace(
                    call_id=call_id,
                    tool_name=name,
                    ok=False,
                    latency_ms=latency_ms,
                    sanitized_args=redact_sensitive_payload(payload_args),
                    error_code=err_code,
                    error_message=err_msg,
                )
            )
            response = ToolCallResponse(
                call_id=call_id,
                name=name,
                ok=False,
                latency_ms=latency_ms,
                error_code=err_code,
                error_message=err_msg,
                error_details=err_details,
            )
            if raise_on_error:
                raise McpToolError(code=err_code, message=err_msg, details=err_details)
            return response

        safe_raw = redact_sensitive_payload(raw_data or {})
        llm_input = safe_raw if isinstance(safe_raw, dict) else {}
        bounded_data, truncated = truncate_tool_payload(llm_input, self._max_result_chars)
        self._traces.append(
            ToolExecutionTrace(
                call_id=call_id,
                tool_name=name,
                ok=True,
                latency_ms=latency_ms,
                sanitized_args=redact_sensitive_payload(payload_args),
                sanitized_summary=_summarize_result(raw_data),
                truncated=truncated,
            )
        )
        return ToolCallResponse(
            call_id=call_id,
            name=name,
            ok=True,
            latency_ms=latency_ms,
            data=bounded_data,
            server_data=raw_data or {},
            truncated=truncated,
        )

    async def aclose(self) -> None:
        if self._closed:
            return
        owner = self._owner_task
        current = asyncio.current_task()
        if owner is not None and current is not None and owner is not current:
            raise McpTransportError(
                "McpToolClient must be initialized and closed in the same asyncio task "
                "(use 'async with McpToolClient(...)').",
                code="MCP_CROSS_TASK_CLOSE",
                retryable=False,
            )
        self._closed = True
        stack = self._stack
        self._stack = None
        self._session = None
        self._owner_task = None
        if stack is not None:
            await stack.aclose()


# Alias matching package contract naming.
McpClient = McpToolClient
