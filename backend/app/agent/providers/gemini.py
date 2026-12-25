"""Official Google Gen AI Python SDK adapter implementing LLMProvider (ADR-009)."""

from __future__ import annotations

import asyncio
import base64
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app.agent.contracts import TokenUsage, ToolCallRequest, ToolSchemaSpec
from app.agent.errors import (
    AgentConfigError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.agent.providers.base import (
    ProviderDone,
    ProviderEvent,
    ProviderMessage,
    ProviderTextDelta,
    ProviderToolCalls,
)
from app.agent.schema_converter import mcp_tool_to_gemini_schema
from app.core.logging import sanitize_text

_FINISH_REASON_MAP: dict[str, str] = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "safety",
    "RECITATION": "safety",
    "BLOCKLIST": "safety",
    "PROHIBITED_CONTENT": "safety",
    "SPII": "safety",
    "IMAGE_SAFETY": "safety",
}
_SAFETY_BLOCK_REASONS: frozenset[str] = frozenset(
    {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY"}
)
_FAILED_FUNCTION_FINISH_REASONS: frozenset[str] = frozenset(
    {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}
)


def _scrub_key(text: str, api_key: str) -> str:
    scrubbed = sanitize_text(text)
    if api_key:
        scrubbed = scrubbed.replace(api_key, "[REDACTED]")
    return scrubbed


def _encode_thought_signature(raw: Any) -> str | None:
    if isinstance(raw, bytes):
        return base64.b64encode(raw).decode("ascii")
    if isinstance(raw, str) and raw:
        return raw
    return None


def _decode_thought_signature(encoded: Any) -> bytes | None:
    if isinstance(encoded, bytes):
        return encoded
    if isinstance(encoded, str) and encoded:
        try:
            return base64.b64decode(encoded.encode("ascii"))
        except Exception:
            return None
    return None


def _to_gemini_contents(messages: list[ProviderMessage]) -> list[genai_types.Content]:
    contents: list[genai_types.Content] = []
    for msg in messages:
        if msg.role == "user":
            contents.append(
                genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=msg.text)])
            )
        elif msg.role == "assistant":
            parts: list[genai_types.Part] = []
            if msg.text:
                parts.append(genai_types.Part.from_text(text=msg.text))
            for call in msg.tool_calls:
                sig = _decode_thought_signature(call.provider_metadata.get("thought_signature"))
                fc = genai_types.FunctionCall(
                    id=call.call_id,
                    name=call.name,
                    args=dict(call.arguments),
                )
                part_kwargs: dict[str, Any] = {"function_call": fc}
                if sig is not None:
                    part_kwargs["thought_signature"] = sig
                parts.append(genai_types.Part(**part_kwargs))
            if parts:
                contents.append(genai_types.Content(role="model", parts=parts))
        elif msg.role == "tool":
            parts = [
                genai_types.Part(
                    function_response=genai_types.FunctionResponse(
                        id=res.call_id,
                        name=res.name,
                        response=res.response,
                    )
                )
                for res in msg.tool_results
            ]
            if parts:
                contents.append(genai_types.Content(role="user", parts=parts))
    return contents


def _build_gemini_tools(tools: list[ToolSchemaSpec]) -> list[genai_types.Tool]:
    if not tools:
        return []
    declarations = [
        genai_types.FunctionDeclaration(**mcp_tool_to_gemini_schema(tool).as_declaration_dict())
        for tool in tools
    ]
    return [genai_types.Tool(function_declarations=declarations)]


def _extract_usage(
    meta: Any,
    *,
    provider_name: str,
    model_id: str,
) -> TokenUsage:
    if meta is None:
        return TokenUsage(provider=provider_name, model_id=model_id, cost_known=False)
    return TokenUsage(
        provider=provider_name,
        model_id=model_id,
        input_tokens=getattr(meta, "prompt_token_count", None),
        output_tokens=getattr(meta, "candidates_token_count", None),
        thinking_tokens=getattr(meta, "thoughts_token_count", None),
        cached_tokens=getattr(meta, "cached_content_token_count", None),
        tool_use_prompt_tokens=getattr(meta, "tool_use_prompt_token_count", None),
        total_tokens=getattr(meta, "total_token_count", None),
        cost_usd=None,
        # Exact cost requires verified pricing table metadata; never fabricate costs.
        cost_known=False,
    )


class GeminiProvider:
    """Async streaming tool-calling adapter backed by the official google-genai SDK."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model_id: str = "gemini-3.5-flash-lite",
        client: Any | None = None,
    ) -> None:
        cleaned_key = (api_key or "").strip()
        if not cleaned_key and client is None:
            raise AgentConfigError(
                "GEMINI_API_KEY is required when LLM_PROVIDER=gemini. "
                "Set GEMINI_API_KEY in .env (never commit it) or use mock provider in tests."
            )
        self._api_key = cleaned_key
        self.model_id = (model_id or "").strip() or "gemini-3.5-flash-lite"
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            # Disable uncontrolled SDK retries (attempts=1); orchestrator owns retry policy.
            http_options = genai_types.HttpOptions(
                retry_options=genai_types.HttpRetryOptions(attempts=1)
            )
            self._client = genai.Client(api_key=cleaned_key, http_options=http_options)

    async def stream_chat(
        self,
        *,
        system_instruction: str,
        messages: list[ProviderMessage],
        tools: list[ToolSchemaSpec],
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> AsyncIterator[ProviderEvent]:
        started = time.perf_counter()
        contents = _to_gemini_contents(messages)
        gemini_tools = _build_gemini_tools(tools)
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=gemini_tools or None,
            max_output_tokens=max_output_tokens,
            temperature=0.0,
            # Orchestrator / ApprovalGate own every MCP tool call deterministically.
            automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
        )

        collected_calls: list[ToolCallRequest] = []
        last_usage: Any = None
        last_finish_reason: str | None = None

        try:
            deadline = asyncio.get_running_loop().time() + timeout_seconds
            async with asyncio.timeout_at(deadline):
                stream = await self._client.aio.models.generate_content_stream(
                    model=self.model_id,
                    contents=contents,
                    config=config,
                )
            aiter = stream.__aiter__()
            while True:
                # Keep timeout scope strictly around SDK awaits, never across yield.
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                try:
                    async with asyncio.timeout_at(deadline):
                        chunk = await aiter.__anext__()
                except StopAsyncIteration:
                    break

                if getattr(chunk, "usage_metadata", None) is not None:
                    last_usage = chunk.usage_metadata

                candidates = getattr(chunk, "candidates", None) or []
                if not candidates:
                    feedback = getattr(chunk, "prompt_feedback", None)
                    block_reason = getattr(feedback, "block_reason", None)
                    if block_reason is not None:
                        reason_name = getattr(block_reason, "name", str(block_reason)).upper()
                        if reason_name in _SAFETY_BLOCK_REASONS:
                            last_finish_reason = reason_name
                        else:
                            raise ProviderError(
                                f"Gemini blocked the prompt ({reason_name}).",
                                code="PROMPT_BLOCKED",
                                retryable=False,
                            )
                    continue
                candidate = candidates[0]
                finish = getattr(candidate, "finish_reason", None)
                if finish is not None:
                    last_finish_reason = getattr(finish, "name", str(finish))

                content = getattr(candidate, "content", None)
                parts = getattr(content, "parts", None) or []
                for part in parts:
                    # Drop hidden model reasoning / thought parts — never expose to UI or logs.
                    if getattr(part, "thought", False):
                        continue
                    text = getattr(part, "text", None)
                    if isinstance(text, str) and text:
                        yield ProviderTextDelta(text=text)
                    fc = getattr(part, "function_call", None)
                    if fc is not None:
                        name = getattr(fc, "name", None)
                        raw_args = getattr(fc, "args", None)
                        if not isinstance(name, str) or not name:
                            raise ProviderError("Gemini returned a malformed function call.")
                        if raw_args is None:
                            args_dict: dict[str, Any] = {}
                        elif isinstance(raw_args, dict):
                            args_dict = dict(raw_args)
                        else:
                            raise ProviderError(
                                "Gemini returned non-object function call arguments."
                            )
                        call_id = getattr(fc, "id", None) or f"call_{uuid.uuid4().hex[:12]}"
                        sig_encoded = _encode_thought_signature(
                            getattr(part, "thought_signature", None)
                        )
                        provider_meta = {"thought_signature": sig_encoded} if sig_encoded else {}
                        collected_calls.append(
                            ToolCallRequest(
                                call_id=str(call_id),
                                name=name,
                                arguments=args_dict,
                                provider_metadata=provider_meta,
                            )
                        )
        except TimeoutError as exc:
            raise ProviderTimeoutError() from exc
        except genai_errors.APIError as exc:
            status_code = getattr(exc, "code", None)
            safe_msg = _scrub_key(getattr(exc, "message", "") or type(exc).__name__, self._api_key)
            if status_code == 429:
                raise ProviderRateLimitError() from None
            raise ProviderError(
                f"Gemini API request failed ({status_code or 'error'}): {safe_msg}",
                retryable=bool(status_code and status_code >= 500),
            ) from None
        except (ProviderError, ProviderTimeoutError, ProviderRateLimitError):
            raise
        except Exception as exc:
            safe_msg = _scrub_key(str(exc), self._api_key)
            raise ProviderError(
                f"Gemini streaming failed ({type(exc).__name__}): {safe_msg}"
            ) from None

        finish_upper = (last_finish_reason or "").upper()
        if finish_upper in _FAILED_FUNCTION_FINISH_REASONS:
            raise ProviderError(
                f"Gemini failed to generate a valid function call ({finish_upper}).",
                code=finish_upper,
                retryable=True,
            )
        if not finish_upper:
            raise ProviderError(
                "Gemini stream ended without a terminal finish reason.",
                code="INCOMPLETE_STREAM",
                retryable=True,
            )
        if collected_calls:
            yield ProviderToolCalls(calls=tuple(collected_calls))
            stop_reason = "tool_calls"
        else:
            mapped = _FINISH_REASON_MAP.get(finish_upper, "stop")
            stop_reason = mapped

        latency_ms = round((time.perf_counter() - started) * 1000)
        yield ProviderDone(
            stop_reason=stop_reason,  # type: ignore[arg-type]
            usage=_extract_usage(
                last_usage, provider_name=self.provider_name, model_id=self.model_id
            ),
            latency_ms=latency_ms,
        )

    async def aclose(self) -> None:
        if not self._owns_client:
            return
        aio = getattr(self._client, "aio", None)
        aclose = getattr(aio, "aclose", None)
        if callable(aclose):
            await aclose()
