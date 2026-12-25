"""Tests for provider-independent LLM infrastructure, MockLLMProvider, and GeminiProvider."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors

from app.agent.contracts import ToolCallRequest, ToolSchemaSpec
from app.agent.errors import (
    AgentConfigError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.agent.providers import create_llm_provider
from app.agent.providers.base import (
    ProviderDone,
    ProviderMessage,
    ProviderTextDelta,
    ProviderToolCalls,
    ProviderToolResult,
)
from app.agent.providers.gemini import GeminiProvider, _to_gemini_contents
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.core.config import Settings

_SAMPLE_TOOL = ToolSchemaSpec(
    name="search_restaurants",
    description="Search restaurants.",
    input_schema={
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": [],
    },
)


def _settings(**kwargs) -> Settings:
    return Settings(_env_file=None, DATABASE_URL="sqlite://", **kwargs)


def test_provider_selection_missing_key_and_no_silent_mock_fallback() -> None:
    cfg = _settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="", GEMINI_MODEL="gemini-3.5-flash-lite")
    assert cfg.llm_model == "gemini-3.5-flash-lite"
    # Missing key must never silently substitute MockLLMProvider.
    with pytest.raises(AgentConfigError):
        create_llm_provider(cfg)

    # Generic LLM_MODEL overrides default cleanly.
    cfg_override = _settings(
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY="synthetic-key",
        LLM_MODEL="gemini-3.1-flash-lite",
    )
    provider = create_llm_provider(cfg_override)
    assert isinstance(provider, GeminiProvider)
    assert provider.model_id == "gemini-3.1-flash-lite"

    # Mock forbidden in production even when explicitly requested.
    prod_mock = _settings(APP_ENV="production", LLM_PROVIDER="mock")
    with pytest.raises(AgentConfigError) as exc:
        create_llm_provider(prod_mock)
    assert exc.value.code == "MOCK_PROVIDER_FORBIDDEN"

    # Invalid provider rejected by Settings validation.
    with pytest.raises(ValueError, match="Unsupported LLM_PROVIDER"):
        _settings(LLM_PROVIDER="unknown-provider")


def test_gemini_provider_disables_uncontrolled_sdk_retries(monkeypatch) -> None:
    captured: dict = {}

    def _fake_client(*, api_key: str, http_options=None):
        captured["has_key"] = bool(api_key)
        captured["http_options"] = http_options
        return SimpleNamespace(aio=SimpleNamespace(models=MagicMock(), aclose=MagicMock()))

    monkeypatch.setattr("app.agent.providers.gemini.genai.Client", _fake_client)
    GeminiProvider(api_key="synthetic-key", model_id="gemini-3.5-flash-lite")
    assert captured["has_key"] is True
    assert captured["http_options"] is not None
    assert captured["http_options"].retry_options.attempts == 1


def test_mock_provider_streaming_tools_errors_and_timeouts() -> None:
    async def run() -> None:
        call1 = ToolCallRequest(
            call_id="c1", name="search_restaurants", arguments={"query": "dosa"}
        )
        call2 = ToolCallRequest(call_id="c2", name="view_cart", arguments={})
        provider = MockLLMProvider(
            scripts=[
                MockTurnScript(
                    events=(
                        ProviderTextDelta(text="Checking "),
                        ProviderTextDelta(text="options."),
                        ProviderToolCalls(calls=(call1, call2)),
                    )
                ),
                MockTurnScript(events=(), delay_seconds=1.0),
                MockTurnScript(events=(), raise_error=ProviderRateLimitError()),
                MockTurnScript(events=(), raise_error=RuntimeError("boom")),
            ]
        )
        events = [
            ev
            async for ev in provider.stream_chat(
                system_instruction="sys",
                messages=[ProviderMessage(role="user", text="hi")],
                tools=[_SAMPLE_TOOL],
                max_output_tokens=256,
                timeout_seconds=0.5,
            )
        ]
        assert [e.text for e in events if isinstance(e, ProviderTextDelta)] == [
            "Checking ",
            "options.",
        ]
        tool_events = [e for e in events if isinstance(e, ProviderToolCalls)]
        assert len(tool_events) == 1
        assert [c.call_id for c in tool_events[0].calls] == ["c1", "c2"]
        assert isinstance(events[-1], ProviderDone)
        assert events[-1].stop_reason == "tool_calls"
        assert events[-1].usage.cost_known is False

        with pytest.raises(ProviderTimeoutError):
            _ = [
                ev
                async for ev in provider.stream_chat(
                    system_instruction="sys",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=0.1,
                )
            ]
        with pytest.raises(ProviderRateLimitError):
            _ = [
                ev
                async for ev in provider.stream_chat(
                    system_instruction="sys",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=1.0,
                )
            ]
        with pytest.raises(ProviderError):
            _ = [
                ev
                async for ev in provider.stream_chat(
                    system_instruction="sys",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=1.0,
                )
            ]
        await provider.aclose()

    asyncio.run(run())


class _FakeAsyncModels:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.last_kwargs: dict | None = None

    async def generate_content_stream(self, **kwargs):
        self.last_kwargs = kwargs
        return self._handler(**kwargs)


def test_gemini_adapter_normalization_thought_drop_usage_and_redaction() -> None:
    secret_key = "fake-gemini-key-SHOULD-NOT-LEAK-987654"

    async def _gen_ok(**_kwargs):
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason=None,
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(thought=True, text="SECRET HIDDEN REASONING"),
                            SimpleNamespace(thought=False, text="Found "),
                            SimpleNamespace(
                                thought=False,
                                text=None,
                                function_call=SimpleNamespace(
                                    id="fc-1", name="search_restaurants", args={"open_only": True}
                                ),
                                thought_signature=b"sig-bytes",
                            ),
                            SimpleNamespace(
                                thought=False,
                                text=None,
                                function_call=SimpleNamespace(id="fc-2", name="view_cart", args={}),
                                thought_signature=None,
                            ),
                        ]
                    ),
                )
            ],
            usage_metadata=None,
        )
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason=SimpleNamespace(name="STOP"),
                    content=SimpleNamespace(parts=[]),
                )
            ],
            usage_metadata=SimpleNamespace(
                prompt_token_count=120,
                candidates_token_count=34,
                thoughts_token_count=18,
                cached_content_token_count=0,
                tool_use_prompt_token_count=None,
                total_token_count=172,
            ),
        )

    async def run() -> None:
        fake_models = _FakeAsyncModels(_gen_ok)
        fake_client = SimpleNamespace(aio=SimpleNamespace(models=fake_models, aclose=MagicMock()))
        provider = GeminiProvider(
            api_key=secret_key, model_id="gemini-3.5-flash-lite", client=fake_client
        )
        events = [
            ev
            async for ev in provider.stream_chat(
                system_instruction="Be Genie.",
                messages=[ProviderMessage(role="user", text="spicy veg")],
                tools=[_SAMPLE_TOOL],
                max_output_tokens=512,
                timeout_seconds=5.0,
            )
        ]

        # Hidden thought text must never be emitted.
        texts = [e.text for e in events if isinstance(e, ProviderTextDelta)]
        assert texts == ["Found "]
        assert "SECRET HIDDEN REASONING" not in " ".join(texts)

        # Automatic function calling must be disabled so orchestrator owns MCP execution.
        cfg = fake_models.last_kwargs["config"]
        assert cfg.automatic_function_calling.disable is True

        # Multiple tool calls preserve IDs and opaque thought_signature.
        calls_event = next(e for e in events if isinstance(e, ProviderToolCalls))
        assert [c.call_id for c in calls_event.calls] == ["fc-1", "fc-2"]
        assert "thought_signature" in calls_event.calls[0].provider_metadata

        # Usage metadata preserved honestly; cost_known stays False without pricing snapshot.
        done = events[-1]
        assert isinstance(done, ProviderDone)
        assert done.stop_reason == "tool_calls"
        assert done.usage.input_tokens == 120
        assert done.usage.output_tokens == 34
        assert done.usage.thinking_tokens == 18
        assert done.usage.total_tokens == 172
        assert done.usage.cost_usd is None and done.usage.cost_known is False

        # Round-trip tool call + tool response keeps IDs correlated.
        contents = _to_gemini_contents(
            [
                ProviderMessage(role="user", text="spicy veg"),
                ProviderMessage(role="assistant", tool_calls=calls_event.calls),
                ProviderMessage(
                    role="tool",
                    tool_results=(
                        ProviderToolResult(
                            call_id="fc-1", name="search_restaurants", response={"total": 4}
                        ),
                        ProviderToolResult(call_id="fc-2", name="view_cart", response={"total": 0}),
                    ),
                ),
            ]
        )
        assert contents[1].parts[0].function_call.id == "fc-1"
        assert contents[1].parts[0].thought_signature == b"sig-bytes"
        assert contents[2].parts[0].function_response.id == "fc-1"
        assert contents[2].parts[1].function_response.id == "fc-2"

        # Rate-limit (429) maps to ProviderRateLimitError; API key never leaks.
        async def _gen_429(**_kwargs):
            raise genai_errors.APIError(429, {"error": {"message": f"quota {secret_key}"}})
            yield  # pragma: no cover

        rl_provider = GeminiProvider(
            api_key=secret_key,
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_429))),
        )
        with pytest.raises(ProviderRateLimitError) as rl_err:
            _ = [
                ev
                async for ev in rl_provider.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=5.0,
                )
            ]
        assert secret_key not in rl_err.value.message

        # Non-429 error scrubs API key from message.
        async def _gen_500(**_kwargs):
            raise RuntimeError(f"upstream failed with key={secret_key}")
            yield  # pragma: no cover

        err_provider = GeminiProvider(
            api_key=secret_key,
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_500))),
        )
        with pytest.raises(ProviderError) as err:
            _ = [
                ev
                async for ev in err_provider.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=5.0,
                )
            ]
        assert secret_key not in err.value.message

        # Timeout maps to ProviderTimeoutError.
        async def _gen_slow(**_kwargs):
            await asyncio.sleep(5)
            yield  # pragma: no cover

        slow_provider = GeminiProvider(
            api_key=secret_key,
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_slow))),
        )
        with pytest.raises(ProviderTimeoutError):
            _ = [
                ev
                async for ev in slow_provider.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=0.05,
                )
            ]

    asyncio.run(run())


def test_gemini_adapter_rejects_malformed_function_call() -> None:
    async def _gen_bad(**_kwargs):
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason=None,
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                thought=False,
                                text=None,
                                function_call=SimpleNamespace(
                                    id="fc-bad", name="search_restaurants", args="not-a-dict"
                                ),
                            )
                        ]
                    ),
                )
            ],
            usage_metadata=None,
        )

    async def run() -> None:
        provider = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_bad))),
        )
        with pytest.raises(ProviderError, match="non-object"):
            _ = [
                ev
                async for ev in provider.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=5.0,
                )
            ]

    asyncio.run(run())


def test_gemini_adapter_handles_prompt_block_malformed_finish_and_yield_timeout() -> None:
    async def _gen_safety_block(**_kwargs):
        yield SimpleNamespace(
            candidates=[],
            prompt_feedback=SimpleNamespace(block_reason=SimpleNamespace(name="SAFETY")),
            usage_metadata=None,
        )

    async def _gen_other_block(**_kwargs):
        yield SimpleNamespace(
            candidates=[],
            prompt_feedback=SimpleNamespace(block_reason=SimpleNamespace(name="OTHER")),
            usage_metadata=None,
        )

    async def _gen_malformed_finish(**_kwargs):
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason=SimpleNamespace(name="MALFORMED_FUNCTION_CALL"),
                    content=SimpleNamespace(parts=[]),
                )
            ],
            usage_metadata=None,
        )

    async def _gen_fast_chunk(**_kwargs):
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason=None,
                    content=SimpleNamespace(parts=[SimpleNamespace(thought=False, text="Hello")]),
                )
            ],
            usage_metadata=None,
        )
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason=SimpleNamespace(name="STOP"),
                    content=SimpleNamespace(parts=[]),
                )
            ],
            usage_metadata=None,
        )

    async def run() -> None:
        safety = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_safety_block))),
        )
        evs = [
            ev
            async for ev in safety.stream_chat(
                system_instruction="s",
                messages=[],
                tools=[],
                max_output_tokens=64,
                timeout_seconds=2.0,
            )
        ]
        assert isinstance(evs[-1], ProviderDone) and evs[-1].stop_reason == "safety"

        other = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_other_block))),
        )
        with pytest.raises(ProviderError) as blk_exc:
            _ = [
                ev
                async for ev in other.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=2.0,
                )
            ]
        assert blk_exc.value.code == "PROMPT_BLOCKED"

        malformed = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(
                aio=SimpleNamespace(models=_FakeAsyncModels(_gen_malformed_finish))
            ),
        )
        with pytest.raises(ProviderError) as mal_exc:
            _ = [
                ev
                async for ev in malformed.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=2.0,
                )
            ]
        assert mal_exc.value.code == "MALFORMED_FUNCTION_CALL"

        # Slow consumer between chunks triggers ProviderTimeoutError (never raw CancelledError).
        slow_consumer = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_fast_chunk))),
        )
        got: list[ProviderTextDelta] = []
        with pytest.raises(ProviderTimeoutError):
            async for ev in slow_consumer.stream_chat(
                system_instruction="s",
                messages=[],
                tools=[],
                max_output_tokens=64,
                timeout_seconds=0.05,
            ):
                if isinstance(ev, ProviderTextDelta):
                    got.append(ev)
                    await asyncio.sleep(0.08)
        assert [g.text for g in got] == ["Hello"]

        # Valid function_call followed by MALFORMED_FUNCTION_CALL must NOT emit partial calls.
        async def _gen_call_then_malformed(**_kwargs):
            yield SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        finish_reason=None,
                        content=SimpleNamespace(
                            parts=[
                                SimpleNamespace(
                                    thought=False,
                                    text=None,
                                    function_call=SimpleNamespace(
                                        id="fc-part", name="add_to_cart", args={"dish_id": "D1815"}
                                    ),
                                )
                            ]
                        ),
                    )
                ],
                usage_metadata=None,
            )
            yield SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        finish_reason=SimpleNamespace(name="MALFORMED_FUNCTION_CALL"),
                        content=SimpleNamespace(parts=[]),
                    )
                ],
                usage_metadata=None,
            )

        partial = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(
                aio=SimpleNamespace(models=_FakeAsyncModels(_gen_call_then_malformed))
            ),
        )
        emitted: list = []
        with pytest.raises(ProviderError) as part_exc:
            async for ev in partial.stream_chat(
                system_instruction="s",
                messages=[],
                tools=[],
                max_output_tokens=64,
                timeout_seconds=2.0,
            ):
                emitted.append(ev)
        assert part_exc.value.code == "MALFORMED_FUNCTION_CALL"
        assert not any(isinstance(e, ProviderToolCalls) for e in emitted)

        # Stream ending without any terminal finish_reason must raise INCOMPLETE_STREAM.
        async def _gen_incomplete(**_kwargs):
            yield SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        finish_reason=None,
                        content=SimpleNamespace(parts=[SimpleNamespace(thought=False, text="Cut")]),
                    )
                ],
                usage_metadata=None,
            )

        incomplete = GeminiProvider(
            api_key="synthetic-key",
            client=SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModels(_gen_incomplete))),
        )
        with pytest.raises(ProviderError) as inc_exc:
            _ = [
                ev
                async for ev in incomplete.stream_chat(
                    system_instruction="s",
                    messages=[],
                    tools=[],
                    max_output_tokens=64,
                    timeout_seconds=2.0,
                )
            ]
        assert inc_exc.value.code == "INCOMPLETE_STREAM"

    asyncio.run(run())
