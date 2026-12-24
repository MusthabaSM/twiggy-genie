"""End-to-end authenticated cart calls over the official SDK's HTTP transport."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from test_mcp_search import EXPECTED_TOOLS, bearer, issue
from test_mcp_search import live as live

from app.schemas.cart import CartMutationResult, CartSnapshot
from app.schemas.menu import MenuResult
from app.schemas.search import SearchResult


@asynccontextmanager
async def connect(base, token):
    async with (
        httpx.AsyncClient(
            headers=bearer(token), trust_env=False, follow_redirects=False, timeout=12
        ) as http,
        streamable_http_client(base + "/mcp", http_client=http) as (read, write, get_id),
        ClientSession(read, write) as client,
    ):
        info = await client.initialize()
        assert info.capabilities.tools is not None and get_id() is None
        tools = (await client.list_tools()).tools
        assert [t.name for t in tools] == EXPECTED_TOOLS
        for tool in tools:
            assert tool.inputSchema["additionalProperties"] is False
            assert "user_id" not in tool.inputSchema["properties"]
            assert tool.outputSchema["type"] == "object"
            assert tool.annotations.readOnlyHint == (
                tool.name in {"search_restaurants", "get_menu", "view_cart"}
            )
            if tool.name == "add_to_cart":
                assert tool.inputSchema["properties"]["quantity"]["type"] == "integer"
        yield client


async def call(client, name, args, model):
    result = await client.call_tool(name, args)
    assert not result.isError
    return model.model_validate(result.structuredContent)


def test_eval_discovery_to_quantity_adjustment(live):
    base, _ = live
    token = issue(base, budget=1000)

    async def flow():
        async with connect(base, token) as client:
            found = await call(
                client,
                "search_restaurants",
                {"query": "Mysore Masala Dosa", "open_only": True},
                SearchResult,
            )
            shop = next(s for s in found.restaurants if s.id == "R001")
            menu = await call(client, "get_menu", {"restaurant_id": shop.id}, MenuResult)
            dish = menu.items[0]
            assert dish.dish_id == "D0001" and dish.compatible_with_profile
            args = {"dish_id": dish.dish_id, "quantity": 1}
            edit = await call(client, "add_to_cart", args, CartMutationResult)
            first = await call(client, "view_cart", {}, CartSnapshot)
            assert (
                first == edit.cart and first.version == 1 and first.eta_minutes == dish.eta_minutes
            )
            assert first.total == 343 and first.remaining_budget == 657
            update = await call(
                client, "add_to_cart", dict(args, mode="set", quantity=2), CartMutationResult
            )
            second = await call(client, "view_cart", {}, CartSnapshot)
            assert second == update.cart and second.version == 2 and second.cart_id == first.cart_id
            assert second.total == 686 and second.remaining_budget == 314
            assert second.eta_minutes == first.eta_minutes + 2
            assert second.items[0].quantity == 2

    asyncio.run(flow())


def test_sdk_structured_errors_leave_cart_intact(live):
    base, _ = live
    token = issue(base, allergens=["gluten"])

    async def flow():
        async with connect(base, token) as client:
            add = "add_to_cart"
            command = {"dish_id": "D0001"}
            saved = await call(client, add, command, CartMutationResult)
            for tool, args, code in [
                ("view_cart", {"user_id": "private-value"}, "VALIDATION_ERROR"),
                ("get_menu", {"restaurant_id": "R999"}, "NOT_FOUND"),
                (add, dict(command, user_id="private-value"), "VALIDATION_ERROR"),
                (add, dict(command, quantity="1"), "INVALID_QUANTITY"),
                (add, dict(command, quantity=True), "INVALID_QUANTITY"),
                (add, dict(command, quantity=1.5), "INVALID_QUANTITY"),
                (add, dict(command, budget="685.99"), "BUDGET_EXCEEDED"),
                (add, {"dish_id": "D0151"}, "CROSS_RESTAURANT_CART"),
                (add, {"dish_id": "D0002"}, "DIET_VIOLATION"),
                (
                    add,
                    {"dish_id": "D0003", "replace_dish_id": "D0001", "mode": "replace"},
                    "ALLERGEN_VIOLATION",
                ),
            ]:
                result = await client.call_tool(tool, args)
                assert result.isError
                assert result.structuredContent["error"]["code"] == code
                assert json.loads(result.content[0].text) == result.structuredContent
                assert "private-value" not in str(result)
            assert await call(client, "view_cart", {}, CartSnapshot) == saved.cart
            replaced = await call(
                client,
                add,
                {"dish_id": "D0005", "replace_dish_id": "D0001", "mode": "replace"},
                CartMutationResult,
            )
            assert replaced.cart.version == 2 and replaced.cart.items[0].dish_id == "D0005"
            empty = await call(client, add, {"mode": "clear"}, CartMutationResult)
            assert empty.cart.is_empty and empty.cart.version == 3

    asyncio.run(flow())


def test_independent_sdk_identities(live):
    base, _ = live
    tokens = issue(base), issue(base)

    async def flow():
        async with connect(base, tokens[0]) as a, connect(base, tokens[1]) as b:
            saved = await call(a, "add_to_cart", {"dish_id": "D0001"}, CartMutationResult)
            assert (await call(b, "view_cart", {}, CartSnapshot)).cart_id is None
            other = await call(b, "add_to_cart", {"dish_id": "D0005"}, CartMutationResult)
            assert other.cart.cart_id != saved.cart.cart_id
            assert await call(a, "view_cart", {}, CartSnapshot) == saved.cart

    asyncio.run(flow())
