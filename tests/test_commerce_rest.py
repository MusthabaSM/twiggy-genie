"""Authenticated REST adapter tests for menu, cart, preview, and checkout routes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import hash_access_token
from app.db.session import get_db
from app.main import create_app
from app.models import AuthToken, User, UserProfile
from app.services.seed import seed_database


class _NoopMcp:
    @staticmethod
    async def app(_scope: Any, _receive: Any, _send: Any) -> None:
        raise AssertionError("MCP intentionally unused in REST commerce tests.")

    @asynccontextmanager
    async def lifespan(self):
        yield


@pytest.fixture
def commerce_api():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _record) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    with engine.connect() as conn:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()

    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False, autoflush=False)
    with factory() as seed_db:
        seed_database(seed_db)
        seed_db.commit()

    def _issue_bearer(
        *, address: str | None = "12 MG Road, Bengaluru", is_eval: bool = False
    ) -> str:
        raw = f"tok-{uuid4().hex}"
        with factory() as db:
            user = User(
                email=None if is_eval else f"rest-{uuid4().hex[:8]}@example.com",
                password_hash=None if is_eval else "$argon2id$stub",
                is_eval=is_eval,
            )
            db.add(user)
            db.flush()
            db.add(
                UserProfile(
                    user_id=user.id,
                    full_name="REST Tester",
                    address=address,
                    city="Bengaluru",
                    diet="veg",
                    default_budget=Decimal("2500.00"),
                )
            )
            db.add(
                AuthToken(
                    user_id=user.id,
                    token_hash=hash_access_token(raw),
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                )
            )
            db.commit()
        return raw

    app = create_app(mcp_integration=_NoopMcp())

    def _override_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    with TestClient(app) as client:
        yield client, _issue_bearer

    app.dependency_overrides.clear()
    engine.dispose()


def test_rest_commerce_full_flow_and_user_isolation(commerce_api) -> None:
    client, issue = commerce_api
    alice = {"Authorization": f"Bearer {issue()}"}
    bob = {"Authorization": f"Bearer {issue()}"}

    # Unauthenticated calls rejected with 401.
    for method, path in [
        ("GET", "/api/restaurants/R001/menu"),
        ("GET", "/api/cart"),
        ("POST", "/api/cart/items"),
        ("PATCH", "/api/cart/items/D0001"),
        ("DELETE", "/api/cart/items/D0001"),
        ("POST", "/api/orders/preview"),
        ("POST", "/api/orders/place"),
    ]:
        assert client.request(method, path).status_code == 401

    menu_res = client.get("/api/restaurants/R001/menu", headers=alice)
    assert menu_res.status_code == 200
    assert menu_res.json()["restaurant"]["id"] == "R001"
    assert len(menu_res.json()["items"]) == 25

    # Alice adds D0001 with temporary budget 400.00.
    add_res = client.post(
        "/api/cart/items",
        headers=alice,
        json={"dish_id": "D0001", "quantity": 1, "budget": "400.00"},
    )
    assert add_res.status_code == 200
    assert add_res.json()["cart"]["version"] == 1
    assert add_res.json()["cart"]["effective_budget"] == "400.00"

    # Bob sees an empty isolated cart.
    bob_cart = client.get("/api/cart", headers=bob)
    assert bob_cart.status_code == 200
    assert bob_cart.json()["is_empty"] is True

    # Alice PATCH qty=2 violates persisted 400.00 temp budget without repeating it!
    bad_patch = client.patch("/api/cart/items/D0001", headers=alice, json={"quantity": 2})
    assert bad_patch.status_code == 409
    assert bad_patch.json()["error"]["code"] == "BUDGET_EXCEEDED"

    # Missing body / confirmation_id on place returns CONFIRMATION_MISSING.
    miss = client.post("/api/orders/place", headers=alice)
    assert miss.status_code == 422
    assert miss.json()["error"]["code"] == "CONFIRMATION_MISSING"

    # Alice previews and places order; Bob cannot redeem Alice's confirmation ID.
    preview_res = client.post("/api/orders/preview", headers=alice, json={})
    assert preview_res.status_code == 200
    cid = preview_res.json()["confirmation_id"]

    bob_place = client.post("/api/orders/place", headers=bob, json={"confirmation_id": cid})
    assert bob_place.status_code == 404
    assert bob_place.json()["error"]["code"] == "CONFIRMATION_INVALID"

    alice_place = client.post("/api/orders/place", headers=alice, json={"confirmation_id": cid})
    assert alice_place.status_code == 201
    oid = alice_place.json()["order_id"]
    assert alice_place.json()["status"] == "PLACED"

    # Bob cannot track Alice's order.
    assert client.get(f"/api/orders/{oid}", headers=bob).status_code == 404

    # Alice adds then DELETEs line cleanly.
    assert (
        client.post("/api/cart/items", headers=alice, json={"dish_id": "D0001"}).status_code == 200
    )
    del_res = client.delete("/api/cart/items/D0001", headers=alice)
    assert del_res.status_code == 200
    assert del_res.json()["cart"]["is_empty"] is True
