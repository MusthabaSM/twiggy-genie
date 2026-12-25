"""Sanitized domain errors for the Genie agent foundation (providers, MCP client, schemas)."""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.exceptions import AppError
from app.core.logging import sanitize_text


class AgentError(AppError):
    """Base sanitized error for agent infrastructure layers."""

    def __init__(
        self,
        *,
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
        code: str = "AGENT_ERROR",
        message: str = "Agent request could not be completed.",
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            message=sanitize_text(message),
            details=details,
        )
        self.retryable = retryable


class AgentConfigError(AgentError):
    """Raised when a requested LLM provider or MCP target lacks valid configuration."""

    def __init__(self, message: str, *, code: str = "AGENT_MISCONFIGURED") -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code=code,
            message=message,
            retryable=False,
        )


class ProviderError(AgentError):
    """Raised when an upstream LLM provider returns an invalid or failed response."""

    def __init__(
        self,
        message: str = "The language model provider failed to complete the request.",
        *,
        code: str = "PROVIDER_UNAVAILABLE",
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        retryable: bool = False,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            message=message,
            retryable=retryable,
        )


class ProviderTimeoutError(ProviderError):
    """Raised when an LLM streaming call exceeds its configured deadline."""

    def __init__(self, message: str = "The language model request timed out.") -> None:
        super().__init__(
            message=message,
            code="PROVIDER_TIMEOUT",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            retryable=True,
        )


class ProviderRateLimitError(ProviderError):
    """Raised when an LLM provider enforces rate limits or quota exhaustion."""

    def __init__(
        self,
        message: str = "The language model provider rate limit was reached. Retry shortly.",
    ) -> None:
        super().__init__(
            message=message,
            code="PROVIDER_RATE_LIMITED",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            retryable=True,
        )


class SchemaConversionError(AgentError):
    """Raised when an MCP JSON Schema cannot be safely converted for a model provider."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="SCHEMA_CONVERSION_ERROR",
            message=message,
            details=details,
            retryable=False,
        )


class McpClientError(AgentError):
    """Base error raised by the authenticated MCP client."""


class McpAuthError(McpClientError):
    """Raised when /mcp rejects missing, invalid, expired, or revoked bearer credentials."""

    def __init__(
        self,
        message: str = "MCP authentication failed.",
        *,
        code: str = "UNAUTHENTICATED",
    ) -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code=code,
            message=message,
            retryable=False,
        )


class McpTransportError(McpClientError):
    """Raised on network, protocol, timeout, or HTTP transport failures reaching /mcp."""

    def __init__(
        self,
        message: str = "Could not reach the MCP server.",
        *,
        code: str = "MCP_TRANSPORT_ERROR",
        status_code: int = status.HTTP_503_SERVICE_UNAVAILABLE,
        retryable: bool = False,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            message=message,
            retryable=retryable,
        )


class McpToolError(McpClientError):
    """Raised when /mcp executes a tool call and returns a structured isError domain error."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        status_code: int = status.HTTP_409_CONFLICT,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            message=message,
            details=details,
            retryable=False,
        )
