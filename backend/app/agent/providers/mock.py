"""Deterministic mock LLM provider for isolated unit and CI testing (never M6 live eval)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass

from app.agent.contracts import TokenUsage, ToolSchemaSpec
from app.agent.errors import ProviderError, ProviderRateLimitError, ProviderTimeoutError
from app.agent.providers.base import (
    ProviderDone,
    ProviderEvent,
    ProviderMessage,
    ProviderTextDelta,
    ProviderToolCalls,
)


@dataclass(frozen=True, slots=True)
class MockTurnScript:
    """One scripted provider response step for deterministic testing."""

    events: tuple[ProviderEvent, ...]
    raise_error: Exception | None = None
    delay_seconds: float = 0.0


class MockLLMProvider:
    """Scripted async LLMProvider. Never silently substituted for Gemini in production."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        model_id: str = "mock-deterministic-v1",
        scripts: Sequence[MockTurnScript] = (),
    ) -> None:
        self.model_id = model_id
        self._scripts: list[MockTurnScript] = list(scripts)
        self.recorded_calls: list[dict[str, object]] = []

    def enqueue(self, script: MockTurnScript) -> None:
        self._scripts.append(script)

    async def stream_chat(
        self,
        *,
        system_instruction: str,
        messages: list[ProviderMessage],
        tools: list[ToolSchemaSpec],
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> AsyncIterator[ProviderEvent]:
        self.recorded_calls.append(
            {
                "system_instruction": system_instruction,
                "messages": list(messages),
                "tool_names": [t.name for t in tools],
                "max_output_tokens": max_output_tokens,
                "timeout_seconds": timeout_seconds,
            }
        )
        if not self._scripts:
            yield ProviderTextDelta(text="Mock response.")
            yield ProviderDone(
                stop_reason="stop",
                usage=TokenUsage(
                    provider=self.provider_name,
                    model_id=self.model_id,
                    input_tokens=0,
                    output_tokens=2,
                    total_tokens=2,
                    cost_usd=None,
                    cost_known=False,
                ),
                latency_ms=0,
            )
            return

        script = self._scripts.pop(0)
        if script.delay_seconds > timeout_seconds:
            await asyncio.sleep(0)
            raise ProviderTimeoutError()
        if script.delay_seconds > 0:
            await asyncio.sleep(script.delay_seconds)
        if script.raise_error is not None:
            if isinstance(
                script.raise_error, (ProviderError, ProviderTimeoutError, ProviderRateLimitError)
            ):
                raise script.raise_error
            raise ProviderError(str(script.raise_error))

        has_done = False
        for event in script.events:
            if isinstance(event, ProviderDone):
                has_done = True
            yield event
            await asyncio.sleep(0)

        if not has_done:
            stop = (
                "tool_calls"
                if any(isinstance(e, ProviderToolCalls) for e in script.events)
                else "stop"
            )
            yield ProviderDone(
                stop_reason=stop,
                usage=TokenUsage(
                    provider=self.provider_name,
                    model_id=self.model_id,
                    cost_usd=None,
                    cost_known=False,
                ),
                latency_ms=0,
            )

    async def aclose(self) -> None:
        return
