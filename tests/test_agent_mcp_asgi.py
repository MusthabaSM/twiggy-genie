"""In-process ASGITransport integration tests for McpToolClient inside FastAPI lifespan."""

from __future__ import annotations

import ast
import asyncio
import pathlib
import time

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_mcp_search import live as live

from app.agent.contracts import ALL_MANDATORY_MCP_TOOLS
from app.agent.errors import McpAuthError, McpTransportError
from app.agent.mcp_client import McpToolClient
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.services.auth import rate_limiter
from app.services.seed import seed_database


def test_agent_package_has_no_direct_commerce_db_bypass() -> None:
    agent_root = pathlib.Path(__file__).resolve().parents[1] / "backend" / "app" / "agent"
    forbidden_prefixes = (
        "sqlalchemy",
        "app.db",
        "app.models",
        "app.services",
        "app.api",
    )
    violations: list[str] = []
    for py_file in sorted(agent_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(forbidden_prefixes):
                        violations.append(f"{py_file.name}: import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith(forbidden_prefixes)
            ):
                violations.append(f"{py_file.name}: from {node.module}")
    assert violations == []


def test_mcp_client_asgi_transport_inside_lifespan_and_latency_comparison(
    tmp_path, live, monkeypatch
) -> None:
    db_file = tmp_path / "asgi_isolated.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)

    monkeypatch.setattr(db_session, "SessionLocal", factory)
    rate_limiter.reset()
    app = create_app()
    loopback_base, _ = live

    async def _issue_token_asgi(budget: int, allergens: list[str] | None = None) -> str:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client:
            resp = await client.post(
                "/api/eval/token",
                json={
                    "diet": "veg",
                    "allergens": allergens or [],
                    "city": "Bengaluru",
                    "budget": budget,
                },
            )
            assert resp.status_code == 200
            return resp.json()["token"]

    async def _issue_token_loopback(budget: int, allergens: list[str] | None = None) -> str:
        async with httpx.AsyncClient(base_url=loopback_base) as client:
            resp = await client.post(
                "/api/eval/token",
                json={
                    "diet": "veg",
                    "allergens": allergens or [],
                    "city": "Bengaluru",
                    "budget": budget,
                },
            )
            assert resp.status_code == 200
            return resp.json()["token"]

    async def run() -> tuple[float, float]:
        # ASGITransport does NOT emit lifespan events; run inside actual FastAPI lifespan.
        async with app.router.lifespan_context(app):
            alice_token = await _issue_token_asgi(1000, ["peanut"])
            bob_token = await _issue_token_asgi(500)

            # Invalid token rejected cleanly as McpAuthError (401).
            with pytest.raises(McpAuthError):
                async with McpToolClient(bearer_token="invalid-asgi-token", asgi_app=app):
                    pass

            # Comparable read-only sequence timing (init + list + search + menu + view_cart).
            t0 = time.perf_counter()
            async with McpToolClient(bearer_token=alice_token, asgi_app=app) as alice:
                tools = await alice.list_tools()
                assert [t.name for t in tools] == list(ALL_MANDATORY_MCP_TOOLS)

                search = await alice.call_tool(
                    "search_restaurants",
                    {"min_spice_level": 4, "max_eta_minutes": 30, "open_only": True},
                )
                assert search.ok is True and search.data is not None
                assert search.data["total"] == 4

                menu = await alice.call_tool("get_menu", {"restaurant_id": "R073"})
                assert menu.ok is True and menu.data is not None
                assert menu.data["total"] == 25

                empty_cart = await alice.call_tool("view_cart", {})
                assert empty_cart.ok is True and empty_cart.data is not None
                assert empty_cart.data["is_empty"] is True
            asgi_ms = (time.perf_counter() - t0) * 1000.0

            # Separate mutation + isolation + cross-task close check.
            async with McpToolClient(bearer_token=alice_token, asgi_app=app) as alice2:
                added = await alice2.call_tool("add_to_cart", {"dish_id": "D1815", "quantity": 1})
                assert added.ok is True and added.data is not None
                assert added.data["changed"] is True

                cart = await alice2.call_tool("view_cart", {})
                assert cart.ok is True and cart.data is not None
                assert cart.data["total"] == "272.00"

                async def _foreign_close() -> None:
                    with pytest.raises(McpTransportError) as exc:
                        await alice2.aclose()
                    assert exc.value.code == "MCP_CROSS_TASK_CLOSE"

                await asyncio.create_task(_foreign_close())

                for trace in alice2.traces:
                    assert alice_token not in str(trace.model_dump())

            await alice2.aclose()
            with pytest.raises(McpTransportError):
                await alice2.call_tool("view_cart", {})

            async with McpToolClient(bearer_token=bob_token, asgi_app=app) as bob:
                bob_cart = await bob.call_tool("view_cart", {})
                assert bob_cart.ok is True and bob_cart.data is not None
                assert bob_cart.data["is_empty"] is True

        # Comparable loopback HTTP read-only sequence timing.
        lb_token = await _issue_token_loopback(1000, ["peanut"])
        t1 = time.perf_counter()
        async with McpToolClient(bearer_token=lb_token, base_url=loopback_base) as lb_client:
            tools = await lb_client.list_tools()
            assert len(tools) == 8
            search = await lb_client.call_tool(
                "search_restaurants",
                {"min_spice_level": 4, "max_eta_minutes": 30, "open_only": True},
            )
            assert search.ok is True and search.data["total"] == 4
            menu = await lb_client.call_tool("get_menu", {"restaurant_id": "R073"})
            assert menu.ok is True and menu.data["total"] == 25
            cart = await lb_client.call_tool("view_cart", {})
            assert cart.ok is True and cart.data["is_empty"] is True
        loopback_ms = (time.perf_counter() - t1) * 1000.0
        return asgi_ms, loopback_ms

    try:
        asgi_ms, loopback_ms = asyncio.run(run())
        print(f"ASGI_VS_LOOPBACK_MS: asgi={asgi_ms:.1f}ms loopback={loopback_ms:.1f}ms")
        assert asgi_ms >= 0 and loopback_ms >= 0
    finally:
        engine.dispose()
