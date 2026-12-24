"""Real loopback Streamable HTTP with an isolated database and official MCP client."""

import asyncio
import json
import logging
import math
import socket
import threading
import time
from contextlib import contextmanager
from decimal import Decimal

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.locations import CITY_FALLBACK_COORDINATES
from app.db import session
from app.db.base import Base
from app.main import create_app
from app.schemas.search import SearchResult
from app.services.auth import rate_limiter
from app.services.eta import delivery
from app.services.seed import DATA, seed_database

EXPECTED_TOOLS = [
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
]


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    path = tmp_path_factory.mktemp("mcp") / "isolated.db"
    engine = create_engine(
        f"sqlite:///{path.as_posix()}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    with factory() as db:
        seed_database(db)
    try:
        with serve_mcp(factory) as running:
            yield running
    finally:
        engine.dispose()


@contextmanager
def serve_mcp(factory):
    """Run the stock app against a test-owned factory on an ephemeral HTTP port."""
    with pytest.MonkeyPatch.context() as patch, socket.socket() as sock:
        patch.setattr(session, "SessionLocal", factory)
        patch.setattr(settings, "database_url", "")
        patch.setattr(settings, "log_level", "WARNING")
        patch.setenv("PUBLIC_BASE_URL", "https://twiggy.example")
        root = logging.getLogger()
        patch.setattr(root, "handlers", [])
        patch.setattr(root, "level", root.level)
        for name in ("uvicorn.access", "sqlalchemy.engine"):
            logger = logging.getLogger(name)
            patch.setattr(logger, "propagate", logger.propagate)
        rate_limiter.reset()
        app = create_app()
        assert "/api/restaurants" in app.openapi()["paths"]
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_config=None,
                access_log=False,
                ws="none",
                lifespan="on",
                timeout_graceful_shutdown=3,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield base, factory
        finally:
            server.should_exit = True
            thread.join(timeout=8)
            rate_limiter.reset()
            assert not thread.is_alive()
            assert factory.kw["bind"].pool.checkedout() == 0


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def issue(base, city="Bengaluru", diet="veg", **kwargs):
    response = httpx.post(
        base + "/api/eval/token", json=dict(city=city, diet=diet, **kwargs), trust_env=False
    )
    assert response.status_code == 200
    return response.json()["token"]


async def invoke(base, token, arguments):
    async with (
        httpx.AsyncClient(
            headers=bearer(token), trust_env=False, follow_redirects=False, timeout=10
        ) as http,
        streamable_http_client(base + "/mcp", http_client=http) as (read, write, get_id),
        ClientSession(read, write) as client,
    ):
        init = await client.initialize()
        assert init.capabilities.tools is not None and get_id() is None
        tools = (await client.list_tools()).tools
        assert [tool.name for tool in tools] == EXPECTED_TOOLS
        tool = tools[0]
        assert tool.inputSchema["additionalProperties"] is False
        assert "user_id" not in tool.inputSchema["properties"]
        assert "min_spice_level" in tool.inputSchema["properties"]
        assert tool.outputSchema["properties"]["restaurants"]["type"] == "array"
        return await client.call_tool(tool.name, arguments)


def eligible_catalogue(city, cap):
    """Independent full-catalogue check, before the per-shop preview limit."""
    target = CITY_FALLBACK_COORDINATES[city]
    shops = {
        r["id"]: r
        for r in json.loads((DATA / "restaurants.json").read_text("utf-8"))
        if r["city"] == city and r["is_open"]
    }
    expected = {}
    for item in json.loads((DATA / "dishes.json").read_text("utf-8")):
        shop = shops.get(item["restaurant_id"])
        if not shop or item["veg_type"] != "veg" or "peanut" in item["allergens"]:
            continue
        if item["price"] > cap or item["spice_level"] < 4:
            continue
        a, b = math.radians(shop["lat"]), math.radians(target.lat)
        delta = math.radians(shop["lng"] - target.lng)
        hav = math.sin((a - b) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(delta / 2) ** 2
        km = 2 * 6371 * math.atan2(math.sqrt(hav), math.sqrt(1 - hav))
        minutes = item["prep_minutes"] + math.ceil(km * 1.3 / 25 * 60)
        if minutes <= 30:
            expected.setdefault(shop["id"], []).append(
                (
                    item["prep_minutes"],
                    item["price"],
                    item["id"],
                    minutes,
                    sorted(item["allergens"]),
                    item["spice_level"],
                )
            )
    return expected


@pytest.mark.parametrize(
    "city,cap", [(c, 300) for c in CITY_FALLBACK_COORDINATES] + [("Bengaluru", 500)]
)
def test_sdk_example(live, city, cap, monkeypatch):
    base, _ = live
    monkeypatch.setattr(delivery, "delivery_speed_kmh", 25)
    monkeypatch.setattr(delivery, "delivery_road_factor", 1.3)
    token = issue(base, city=city, allergens=["peanut"], budget=cap)
    params = dict(min_spice_level=4, max_eta_minutes=30, open_only=True)
    raw = asyncio.run(invoke(base, token, params))
    assert not raw.isError
    data = SearchResult.model_validate(raw.structuredContent)
    assert data.effective_budget == cap and data.city == city
    assert data.used_city_fallback and (data.restaurants or data.note)
    expected = eligible_catalogue(city, cap)
    assert data.total == len(expected) == len(data.restaurants)
    assert {s.id for s in data.restaurants} == set(expected)
    for shop in data.restaurants:
        assert shop.city == city and shop.is_open
        assert str(shop.delivery_fee) == "0.00"
        assert shop.matching_dish_count == len(expected[shop.id])
        assert shop.eta_minutes == min(row[3] for row in expected[shop.id])
        assert [
            (d.prep_minutes, d.price, d.id, d.eta_minutes, d.allergens, d.spice_level)
            for d in shop.matching_dishes
        ] == sorted(expected[shop.id])[:3]
        for dish in shop.matching_dishes:
            assert dish.veg_type == "veg" and "peanut" not in dish.allergens
            assert dish.spice_level >= 4 and dish.eta_minutes <= 30
            assert dish.estimated_total == dish.price <= Decimal(cap)
            assert dish.estimated_total.as_tuple().exponent == -2
    rest = httpx.get(
        base + "/api/restaurants", headers=bearer(token), params=params, trust_env=False
    )
    assert rest.status_code == 200
    assert rest.json() == raw.structuredContent


def test_quantity_pricing_and_budgets(live):
    base, _ = live
    token = issue(base, allergens=["peanut"], budget=600)
    params = dict(quantity=2, open_only=True, budget="599.99", diet="nonveg")
    raw = asyncio.run(invoke(base, token, params))
    assert not raw.isError
    rest = httpx.get(
        base + "/api/restaurants", headers=bearer(token), params=params, trust_env=False
    )
    assert rest.status_code == 200 and rest.json() == raw.structuredContent
    result = SearchResult.model_validate(raw.structuredContent)
    assert result.restaurants and result.effective_budget == Decimal("599.99")
    for shop in result.restaurants:
        assert shop.delivery_fee == 0 and shop.is_open
        for dish in shop.matching_dishes:
            assert dish.veg_type == "veg" and "peanut" not in dish.allergens
            assert dish.estimated_total == dish.price * 2 < 600


def test_exact_http(live):
    base, _ = live
    token = issue(base)
    headers = {**bearer(token), "Accept": "application/json, text/event-stream"}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with httpx.Client(base_url=base, trust_env=False, headers=headers, follow_redirects=False) as c:
        resp = c.post("/mcp", json=payload)
        assert resp.status_code == 200 and "location" not in resp.headers
        assert resp.headers["cache-control"] == "no-store"
        assert c.post("/mcp/mcp", json=payload).status_code == 404
        assert (
            c.post("/mcp", json=payload, headers={"Origin": "https://other.invalid"}).status_code
            == 403
        )
        assert c.post("/mcp", json=payload, headers={"Host": "other.invalid"}).status_code == 421
        trusted = {"Host": "twiggy.example", "Origin": "https://twiggy.example"}
        assert c.post("/mcp", json=payload, headers=trusted).status_code == 200


def test_filters_and_invalid_inputs(live):
    base, _ = live
    token = issue(base)
    args = dict(exclude_allergens=["gluten", "dairy"], limit=3, diet="nonveg")
    raw = asyncio.run(invoke(base, token, args))
    assert not raw.isError
    results = SearchResult.model_validate(raw.structuredContent)
    assert len(results.restaurants) == 3
    assert all(
        d.veg_type == "veg" and not {"gluten", "dairy"}.intersection(d.allergens)
        for s in results.restaurants
        for d in s.matching_dishes
    )
    for invalid in ({"user_id": "forged"}, {"limit": 21}, {"min_price": 50, "max_price": 1}):
        error = asyncio.run(invoke(base, token, invalid))
        assert error.isError and "Traceback" not in str(error.content)
        r = httpx.get(
            base + "/api/restaurants", params=invalid, headers=bearer(token), trust_env=False
        )
        assert r.status_code == 422
