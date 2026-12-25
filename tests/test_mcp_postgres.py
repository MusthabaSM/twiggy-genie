"""Rollback-isolated PostgreSQL end-to-end eval token -> official MCP SDK -> REST check."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import threading
import time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import uvicorn
from alembic.config import Config
from alembic.script import ScriptDirectory
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker
from test_mcp_search import EXPECTED_TOOLS, eligible_catalogue

from app.core.auth import hash_access_token
from app.core.config import settings
from app.db import session as db_session
from app.main import create_app
from app.models import (
    Allergen,
    AuthToken,
    Cart,
    CartItem,
    Dish,
    DishAllergen,
    Restaurant,
    User,
    UserAllergen,
    UserProfile,
)
from app.schemas.search import SearchResult
from app.services.auth import rate_limiter
from app.services.eta import delivery


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _counts(db: Session) -> dict[str, int]:
    return {
        "restaurants": db.scalar(select(func.count()).select_from(Restaurant)) or 0,
        "dishes": db.scalar(select(func.count()).select_from(Dish)) or 0,
        "allergens": db.scalar(select(func.count()).select_from(Allergen)) or 0,
        "dish_allergens": db.scalar(select(func.count()).select_from(DishAllergen)) or 0,
        "users": db.scalar(select(func.count()).select_from(User)) or 0,
        "user_profiles": db.scalar(select(func.count()).select_from(UserProfile)) or 0,
        "auth_tokens": db.scalar(select(func.count()).select_from(AuthToken)) or 0,
        "user_allergens": db.scalar(select(func.count()).select_from(UserAllergen)) or 0,
        "carts": db.scalar(select(func.count()).select_from(Cart)) or 0,
        "cart_items": db.scalar(select(func.count()).select_from(CartItem)) or 0,
    }


class _LockedSessionWrapper:
    """Serializes single-connection SAVEPOINT sessions safely across Uvicorn worker threads."""

    def __init__(self, inner_factory: sessionmaker[Session], lock: threading.Lock) -> None:
        self._lock = lock
        self._lock.acquire()
        try:
            self._session = inner_factory()
        except Exception:
            self._lock.release()
            raise

    def __getattr__(self, name: str):
        return getattr(self._session, name)

    def close(self) -> None:
        try:
            self._session.close()
        finally:
            self._lock.release()

    def __enter__(self) -> _LockedSessionWrapper:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


@pytest.mark.parametrize("cap", [300, 500])
def test_postgres_full_eval_mcp_rest_integration(monkeypatch: pytest.MonkeyPatch, cap: int) -> None:
    """End-to-end eval token -> official MCP SDK /mcp -> search_restaurants -> REST on dev Neon.

    Uses a single outer transaction with SAVEPOINTs and serialized thread access so every write
    is unconditionally rolled back and verified absent via a separate read-only session.
    """
    if os.getenv("TWIGGY_REVIEW_TARGET") != "owner-confirmed-development":
        pytest.skip("Requires TWIGGY_REVIEW_TARGET=owner-confirmed-development opt-in")
    if (
        "DATABASE_URL" in os.environ
        or settings.app_env != "development"
        or db_session.engine.dialect.name != "postgresql"
        or db_session.engine.dialect.driver != "psycopg"
        or settings.db_echo
        or not (db_session.engine.url.host or "").endswith(".neon.tech")
    ):
        pytest.fail("Unexpected database target for development PostgreSQL MCP integration check")

    real_session_local = db_session.SessionLocal
    with real_session_local() as ro_db:
        ro_db.execute(text("SET TRANSACTION READ ONLY"))
        config = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        head = ScriptDirectory.from_config(config).get_current_head()
        # Shared dev Neon intentionally stays at 0002_checkout_context during Phase 5B
        # until migration 0003_agent_conversations is authorized for shared environments.
        assert ro_db.scalar(text("SELECT version_num FROM alembic_version")) in {
            "0002_checkout_context",
            head,
        }
        before = _counts(ro_db)

    assert (
        before["restaurants"],
        before["dishes"],
        before["allergens"],
        before["dish_allergens"],
    ) == (120, 3000, 7, 3133)

    conn = db_session.engine.connect()
    outer_tx = conn.begin()
    app = None
    sock = None
    server = None
    thread = None
    thread_alive_after_join = False
    tracked_user_ids: set[UUID] = set()
    tracked_token_hashes: set[str] = set()
    try:
        conn.execute(text("SET LOCAL lock_timeout = '2s'"))
        conn.execute(text("SET LOCAL statement_timeout = '10s'"))
        inner_factory = sessionmaker(
            bind=conn,
            class_=Session,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        tx_lock = threading.Lock()

        def _serialized_session() -> _LockedSessionWrapper:
            return _LockedSessionWrapper(inner_factory, tx_lock)

        def _override_get_db():
            db = _serialized_session()
            try:
                yield db
            finally:
                db.close()

        # Preserve root log isolation so credentials/hosts stay out of test output.
        root = logging.getLogger()
        monkeypatch.setattr(root, "handlers", [])
        monkeypatch.setattr(root, "level", root.level)
        monkeypatch.setattr(db_session, "SessionLocal", _serialized_session)
        monkeypatch.setattr(settings, "log_level", "WARNING")
        monkeypatch.setattr(settings, "eval_token_rate_limit_per_minute", 1000)
        monkeypatch.setattr(delivery, "delivery_speed_kmh", 25)
        monkeypatch.setattr(delivery, "delivery_road_factor", 1.3)
        monkeypatch.setenv("PUBLIC_BASE_URL", "https://twiggy-genie.vercel.app")
        rate_limiter.reset()

        app = create_app()
        assert "/api/restaurants" in app.openapi()["paths"]
        from app.db.session import get_db

        app.dependency_overrides[get_db] = _override_get_db

        sock = socket.socket()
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
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started

        with httpx.Client(base_url=base, trust_env=False, follow_redirects=False, timeout=15) as c:
            tok_resp = c.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": cap},
            )
            assert tok_resp.status_code == 200
            assert list(tok_resp.json().keys()) == ["token"]
            token = tok_resp.json()["token"]
            tracked_token_hashes.add(hash_access_token(token))

            prof_resp = c.get("/api/profile", headers=_auth_header(token))
            assert prof_resp.status_code == 200
            tracked_user_ids.add(UUID(prof_resp.json()["user_id"]))

            # Trailing slash rejected without redirect
            slash_resp = c.post("/mcp/", headers=_auth_header(token), json={})
            assert slash_resp.status_code == 404 and "location" not in slash_resp.headers

        async def _run_mcp_call():
            params = {"min_spice_level": 4, "max_eta_minutes": 30, "open_only": True}
            async with (
                httpx.AsyncClient(
                    headers=_auth_header(token),
                    trust_env=False,
                    follow_redirects=False,
                    timeout=15,
                ) as http,
                streamable_http_client(base + "/mcp", http_client=http) as (read, write, get_id),
                ClientSession(read, write) as client,
            ):
                init = await client.initialize()
                assert init.capabilities.tools is not None and get_id() is None
                tools = (await client.list_tools()).tools
                assert [t.name for t in tools] == EXPECTED_TOOLS
                call = await client.call_tool("search_restaurants", params)
                assert not call.isError
                shop = call.structuredContent["restaurants"][0]
                dish = shop["matching_dishes"][0]
                menu = await client.call_tool("get_menu", {"restaurant_id": shop["id"]})
                assert not menu.isError
                assert any(
                    i["dish_id"] == dish["id"] and i["compatible_with_profile"]
                    for i in menu.structuredContent["items"]
                )
                edit = await client.call_tool("add_to_cart", {"dish_id": dish["id"]})
                assert not edit.isError
                view = await client.call_tool("view_cart", {})
                assert not view.isError and view.structuredContent == edit.structuredContent["cart"]
                assert view.structuredContent["version"] == 1
                assert view.structuredContent["total"] == dish["estimated_total"]
                assert view.structuredContent["eta_minutes"] == dish["eta_minutes"]
                return call.structuredContent, params

        mcp_payload, params = asyncio.run(_run_mcp_call())
        parsed = SearchResult.model_validate(mcp_payload)
        assert parsed.city == "Bengaluru"
        assert parsed.effective_budget == Decimal(cap)
        expected = eligible_catalogue(parsed.city, cap)
        assert expected and set(expected) == {shop.id for shop in parsed.restaurants}
        for shop in parsed.restaurants:
            assert shop.is_open and shop.delivery_fee == 0
            assert shop.matching_dish_count == len(expected[shop.id])
            assert [
                (d.prep_minutes, d.price, d.id, d.eta_minutes, d.allergens, d.spice_level)
                for d in shop.matching_dishes
            ] == sorted(expected[shop.id])[:3]
            for dish in shop.matching_dishes:
                assert dish.veg_type == "veg" and "peanut" not in dish.allergens
                assert dish.estimated_total == dish.price <= cap
                assert dish.eta_minutes <= 30 and dish.spice_level >= 4

        with httpx.Client(base_url=base, trust_env=False, follow_redirects=False, timeout=15) as c:
            rest = c.get("/api/restaurants", headers=_auth_header(token), params=params)
            assert rest.status_code == 200
            assert rest.json() == mcp_payload
    finally:
        try:
            if server is not None:
                server.should_exit = True
            if thread is not None:
                thread.join(timeout=8)
                thread_alive_after_join = thread.is_alive()
            if sock is not None:
                sock.close()
            if app is not None:
                app.dependency_overrides.clear()
            rate_limiter.reset()
        finally:
            try:
                if outer_tx.is_active:
                    outer_tx.rollback()
            finally:
                conn.close()

    assert not thread_alive_after_join

    with real_session_local() as verify_db:
        verify_db.execute(text("SET TRANSACTION READ ONLY"))
        after = _counts(verify_db)
        assert after == before
        if tracked_user_ids:
            assert verify_db.scalar(select(func.count()).where(User.id.in_(tracked_user_ids))) == 0
        if tracked_token_hashes:
            assert (
                verify_db.scalar(
                    select(func.count()).where(AuthToken.token_hash.in_(tracked_token_hashes))
                )
                == 0
            )
