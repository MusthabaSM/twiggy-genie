"""Provider-independent protocol and normalized stream types for tool-calling LLMs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from app.agent.contracts import TokenUsage, ToolCallRequest, ToolSchemaSpec


@dataclass(frozen=True, slots=True)
class ProviderToolResult:
    """Normalized MCP tool execution outcome sent back to the language model."""

    call_id: str
    name: str
    response: dict[str, Any]
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    """Provider-independent conversation message."""

    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_calls: tuple[ToolCallRequest, ...] = ()
    tool_results: tuple[ProviderToolResult, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderTextDelta:
    """Incremental assistant text chunk (never hidden reasoning/thought tokens)."""

    text: str


@dataclass(frozen=True, slots=True)
class ProviderToolCalls:
    """One or more normalized tool calls requested by the model in this turn step."""

    calls: tuple[ToolCallRequest, ...]


@dataclass(frozen=True, slots=True)
class ProviderDone:
    """Final event emitted by a provider stream with stop reason, usage, and latency."""

    stop_reason: Literal["stop", "tool_calls", "length", "safety", "error"]
    usage: TokenUsage
    latency_ms: int
    raw_metadata: dict[str, Any] = field(default_factory=dict)


ProviderEvent = ProviderTextDelta | ProviderToolCalls | ProviderDone


class LLMProvider(Protocol):
    """Swappable async streaming tool-calling LLM interface (ADR-009)."""

    provider_name: str
    model_id: str

    def stream_chat(
        self,
        *,
        system_instruction: str,
        messages: list[ProviderMessage],
        tools: list[ToolSchemaSpec],
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> AsyncIterator[ProviderEvent]: ...

    async def aclose(self) -> None: ...
