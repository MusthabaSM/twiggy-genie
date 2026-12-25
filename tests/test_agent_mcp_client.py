"""Integration tests for the genuine authenticated Streamable HTTP McpToolClient."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from test_mcp_search import issue
from test_mcp_search import live as live

from app.agent.contracts import ALL_MANDATORY_MCP_TOOLS
from app.agent.errors import AgentConfigError, McpAuthError, McpTransportError
from app.agent.mcp_client import McpToolClient


def test_mcp_client_rejects_missing_and_untrusted_config() -> None:
    with pytest.raises(McpAuthError):
        McpToolClient(bearer_token="", base_url="http://127.0.0.1:8000")
    with pytest.raises(AgentConfigError):
        McpToolClient(
            bearer_token="tok",
            base_url="https://user:pass@evil.example.com",
        )
    with pytest.raises(AgentConfigError):
        McpToolClient(
            bearer_token="tok",
            base_url="https://*.example.com",
        )
    with pytest.raises(AgentConfigError):
        McpToolClient(
            bearer_token="tok",
            base_url="http://remote.example.com",
        )


def test_mcp_client_auth_discovery_sequence_errors_and_isolation(live) -> None:
    base, _factory = live
    alice_token = issue(base, budget=1000, allergens=["peanut"])
    bob_token = issue(base, budget=500)

    async def run() -> None:
        # Invalid bearer rejected cleanly as McpAuthError (401).
        with pytest.raises(McpAuthError):
            async with McpToolClient(bearer_token="invalid-token", base_url=base):
                pass

        # Authenticated sequence: discover 8 tools -> search -> menu -> add -> view -> errors.
        async with McpToolClient(bearer_token=alice_token, base_url=base) as alice:
            tools = await alice.list_tools()
            assert [t.name for t in tools] == list(ALL_MANDATORY_MCP_TOOLS)

            search = await alice.call_tool(
                "search_restaurants",
                {"min_spice_level": 4, "max_eta_minutes": 30, "open_only": True},
                tool_call_id="tc-search",
            )
            assert search.ok is True and search.call_id == "tc-search"
            assert search.data["total"] == 4

            menu = await alice.call_tool("get_menu", {"restaurant_id": "R073"}, tool_call_id="tc-m")
            assert menu.ok is True and menu.data["total"] == 25

            # Business-rule errors on an empty cart verify dietary and closed-restaurant guards.
            diet_err = await alice.call_tool("add_to_cart", {"dish_id": "D0002"})
            assert diet_err.ok is False and diet_err.error_code == "DIET_VIOLATION"

            closed_err = await alice.call_tool("add_to_cart", {"dish_id": "D0301"})
            assert closed_err.ok is False and closed_err.error_code == "CLOSED_RESTAURANT"

            add = await alice.call_tool(
                "add_to_cart", {"dish_id": "D1815", "quantity": 1}, tool_call_id="tc-add"
            )
            assert add.ok is True and add.data["changed"] is True

            cart = await alice.call_tool("view_cart", {}, tool_call_id="tc-cart")
            assert cart.ok is True and cart.data["total"] == "272.00"

            # Single-restaurant guardrail and schema validation error on populated cart.
            cross_err = await alice.call_tool("add_to_cart", {"dish_id": "D0002"})
            assert cross_err.ok is False and cross_err.error_code == "CROSS_RESTAURANT_CART"

            val_err = await alice.call_tool("view_cart", {"user_id": "spoofed"})
            assert val_err.ok is False and val_err.error_code == "VALIDATION_ERROR"

            # Trace metadata never contains bearer credentials.
            for trace in alice.traces:
                assert alice_token not in str(trace.model_dump())

        # Post-close invocation rejected cleanly; aclose() is idempotent.
        await alice.aclose()
        with pytest.raises(McpTransportError):
            await alice.call_tool("view_cart", {})

        # Bob is strictly isolated from Alice's cart.
        async with McpToolClient(bearer_token=bob_token, base_url=base) as bob:
            bob_cart = await bob.call_tool("view_cart", {})
            assert bob_cart.ok is True and bob_cart.data["is_empty"] is True
            assert bob_token not in str([t.model_dump() for t in bob.traces])

    asyncio.run(run())


def test_mcp_client_never_retries_failed_mutations_and_handles_timeout(monkeypatch) -> None:
    calls = 0

    class _TimeoutSession:
        async def call_tool(self, _name: str, _args: dict):
            nonlocal calls
            calls += 1
            await asyncio.sleep(5)

    async def run() -> None:
        client = McpToolClient(
            bearer_token="synthetic-bearer",
            base_url="http://127.0.0.1:8000",
            timeout_seconds=0.05,
        )
        client._session = _TimeoutSession()  # type: ignore[assignment]
        with pytest.raises(McpTransportError) as exc:
            await client.call_tool("place_order", {"confirmation_id": "secret-cid"})
        assert exc.value.code == "MCP_TIMEOUT"
        assert calls == 1  # Strictly zero automatic retry on non-idempotent mutation!
        # Confirmation secret must be scrubbed from recorded trace args.
        assert "secret-cid" not in str(client.traces[0].model_dump())
        assert client.traces[0].sanitized_args["confirmation_id"] == "[REDACTED]"

    asyncio.run(run())
    _ = httpx  # Explicit check that httpx dependency is wired.


def test_mcp_client_redacts_llm_data_preserves_server_data_and_guards_cross_task_close() -> None:
    class _SecretResult:
        isError = False
        structuredContent = {
            "confirmation_id": "raw-cid-secret",
            "extra_approval_token": "raw-approval-secret",
            "total": "2500.00",
        }
        content = []

    class _FakeSession:
        async def call_tool(self, _name: str, _args: dict):
            return _SecretResult()

    async def run() -> None:
        client = McpToolClient(
            bearer_token="synthetic-bearer",
            base_url="http://127.0.0.1:8000",
            max_result_chars=100,
        )
        client._session = _FakeSession()  # type: ignore[assignment]
        client._owner_task = asyncio.current_task()
        res = await client.call_tool("preview_order", {})
        assert res.ok is True
        # LLM/UI-safe data is redacted and excluded secrets never leak via model_dump/repr.
        assert "raw-cid-secret" not in str(res.data)
        assert "raw-approval-secret" not in str(res.data)
        assert "raw-cid-secret" not in repr(res)
        assert "raw-approval-secret" not in str(res.model_dump())
        # Full unredacted, untruncated server_data remains available strictly for ApprovalGate.
        assert res.server_data is not None
        assert res.server_data["confirmation_id"] == "raw-cid-secret"
        assert res.server_data["extra_approval_token"] == "raw-approval-secret"

        async def _close_elsewhere() -> None:
            with pytest.raises(McpTransportError) as exc:
                await client.aclose()
            assert exc.value.code == "MCP_CROSS_TASK_CLOSE"

        await asyncio.create_task(_close_elsewhere())
        # Owner task can still close idempotently.
        await client.aclose()

        # Post-init AnyIO task-group HTTP 401 unwraps cleanly to McpAuthError;
        # genuine external cancellation preserves CancelledError.
        class _Failing401Stack:
            async def aclose(self) -> None:
                req = httpx.Request("POST", "http://127.0.0.1:8000/mcp")
                resp = httpx.Response(401, request=req)
                raise httpx.HTTPStatusError("401", request=req, response=resp)

        class _CancelScopeSession:
            async def list_tools(self):
                raise asyncio.CancelledError("Cancelled via cancel scope 1234")

        revoked = McpToolClient(bearer_token="revoked-tok", base_url="http://127.0.0.1:8000")
        revoked._session = _CancelScopeSession()  # type: ignore[assignment]
        revoked._stack = _Failing401Stack()  # type: ignore[assignment]
        revoked._owner_task = asyncio.current_task()
        with pytest.raises(McpAuthError):
            await revoked.list_tools()

        class _ExternalCancelSession:
            async def list_tools(self):
                raise asyncio.CancelledError()

        ext = McpToolClient(bearer_token="ok-tok", base_url="http://127.0.0.1:8000")
        ext._session = _ExternalCancelSession()  # type: ignore[assignment]
        ext._owner_task = asyncio.current_task()
        with pytest.raises(asyncio.CancelledError):
            await ext.list_tools()

    asyncio.run(run())
