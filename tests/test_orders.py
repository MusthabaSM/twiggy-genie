"""REST API, ownership, snapshot preservation, checkout helper, and PG tests for orders."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from test_order_lifecycle import seed_sample_order

from app.core.auth import hash_access_token
from app.core.config import settings
from app.core.exceptions import AppError
from app.db import session as db_session
from app.db.session import get_db
from app.main import create_app
from app.models import (
    Allergen,
    AuthToken,
    Cart,
    Dish,
    DishAllergen,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
    Restaurant,
    User,
    UserAllergen,
    UserProfile,
)
from app.services.orders import (
    cancel_order,
    get_database_now,
    record_initial_order_status,
    track_order,
)


class _NoopMcp:
    @staticmethod
    async def app(_scope: Any, _receive: Any, _send: Any) -> None:
        raise AssertionError("MCP intentionally unused in REST order tests.")

    @asynccontextmanager
    async def lifespan(self):
        yield


@pytest.fixture
def order_api_env():
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(test_engine, "connect")
    def _enable_fk(dbapi_conn, _record) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    with test_engine.connect() as conn:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()

    factory = sessionmaker(
        bind=test_engine, class_=Session, autocommit=False, autoflush=False, expire_on_commit=False
    )

    def _override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app = create_app(mcp_integration=_NoopMcp())
    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, factory
    app.dependency_overrides.clear()
    test_engine.dispose()


def _token_for_user(db: Session, user_id: UUID) -> str:
    raw = f"tok-{uuid4().hex}"
    db.add(
        AuthToken(
            user_id=user_id,
            token_hash=hash_access_token(raw),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db.commit()
    return raw


def test_order_rest_endpoints_auth_ownership_and_snapshots(order_api_env) -> None:
    client, factory = order_api_env
    placed = datetime.now(UTC) - timedelta(seconds=5)
    with factory() as db:
        owner_a, order_a = seed_sample_order(
            db, placed_at=placed, unit_price=Decimal("1000.00"), quantity=2
        )
        owner_b, _order_b = seed_sample_order(db, placed_at=placed)
        tok_a = _token_for_user(db, owner_a.user_id)
        tok_b = _token_for_user(db, owner_b.user_id)
        oid_a = str(order_a.id)

    # Unauthenticated -> 401 with Bearer challenge
    for method, path in [
        ("GET", "/api/orders"),
        ("GET", f"/api/orders/{oid_a}"),
        ("POST", f"/api/orders/{oid_a}/cancel"),
    ]:
        resp = client.request(method, path)
        assert resp.status_code == 401
        assert resp.headers["WWW-Authenticate"] == "Bearer"

    headers_a = {"Authorization": f"Bearer {tok_a}"}
    headers_b = {"Authorization": f"Bearer {tok_b}"}

    # Owner A list & track
    listing = client.get("/api/orders", headers=headers_a)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["orders"][0]["order_id"] == oid_a
    assert Decimal(listing.json()["orders"][0]["total"]) == Decimal("2000.00")

    tracked = client.get(f"/api/orders/{oid_a}", headers=headers_a)
    assert tracked.status_code == 200
    body = tracked.json()
    assert body["order_id"] == oid_a
    assert body["status"] == "PLACED"
    assert body["can_cancel"] is True
    assert Decimal(body["total"]) == Decimal("2000.00")
    assert Decimal(body["delivery_fee"]) == Decimal("0.00")
    assert Decimal(body["platform_fee"]) == Decimal("0.00")
    assert Decimal(body["tax"]) == Decimal("0.00")
    assert body["items"][0]["dish_name"] == "Masala Dosa"
    assert Decimal(body["items"][0]["line_total"]) == Decimal("2000.00")
    assert body["estimate"]["estimated_eta_minutes"] is not None
    assert "untrusted" not in tracked.text.lower()

    # Ownership isolation: User B gets identical 404 on User A's order
    other_track = client.get(f"/api/orders/{oid_a}", headers=headers_b)
    missing_track = client.get(f"/api/orders/{uuid4()}", headers=headers_b)
    assert other_track.status_code == 404
    assert missing_track.status_code == 404
    assert other_track.json()["error"]["code"] == missing_track.json()["error"]["code"]
    assert other_track.json()["error"]["message"] == missing_track.json()["error"]["message"]

    other_cancel = client.post(f"/api/orders/{oid_a}/cancel", headers=headers_b)
    assert other_cancel.status_code == 404
    assert other_cancel.json()["error"]["code"] == "ORDER_NOT_FOUND"

    # Invalid order ID -> 422 INVALID_ORDER_ID
    bad_id = client.get("/api/orders/not-a-uuid", headers=headers_a)
    assert bad_id.status_code == 422
    assert bad_id.json()["error"]["code"] == "INVALID_ORDER_ID"

    # Owner A cancels cleanly, then repeat returns 409 ALREADY_CANCELLED
    cancelled = client.post(
        f"/api/orders/{oid_a}/cancel",
        headers=headers_a,
        json={"reason": "Ordered by mistake"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["already_cancelled"] is False
    assert cancelled.json()["reason"] == "Ordered by mistake"

    repeat = client.post(f"/api/orders/{oid_a}/cancel", headers=headers_a)
    assert repeat.status_code == 409
    assert repeat.json()["error"]["code"] == "ALREADY_CANCELLED"


def test_record_initial_order_status_does_not_commit(order_api_env) -> None:
    _client, factory = order_api_env
    with factory() as db:
        auth_user, _ = seed_sample_order(db, placed_at=datetime.now(UTC))
        cart = db.scalar(select(Cart).where(Cart.user_id == auth_user.user_id))
        assert cart is not None
        now = datetime.now(UTC)
        conf = OrderConfirmation(
            user_id=auth_user.user_id,
            cart_id=cart.id,
            cart_version=1,
            restaurant_id="R001",
            delivery_address="12 MG Road",
            total=Decimal("250.00"),
            requires_extra_approval=False,
            created_at=now - timedelta(seconds=5),
            expires_at=now + timedelta(minutes=10),
            redeemed_at=now,
        )
        db.add(conf)
        db.flush()
        order = Order(
            user_id=auth_user.user_id,
            confirmation_id=conf.id,
            restaurant_id="R001",
            delivery_address="12 MG Road",
            subtotal=Decimal("250.00"),
            delivery_fee=Decimal("0.00"),
            platform_fee=Decimal("0.00"),
            tax=Decimal("0.00"),
            total=Decimal("250.00"),
            extra_approval_confirmed=False,
            created_at=now,
        )
        db.add(order)
        db.flush()
        record_initial_order_status(db, order, occurred_at=now)
        oid = order.id
        db.rollback()

    with factory() as check_db:
        assert check_db.get(Order, oid) is None
        assert check_db.scalar(select(func.count()).where(OrderStatusHistory.order_id == oid)) == 0


def test_postgres_order_lifecycle_clock_triggers_and_rollback() -> None:
    """Rollback-isolated check on owner-confirmed dev Neon PG (single connection, no commit)."""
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
        pytest.fail("Unexpected database target for development PostgreSQL order verification")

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
            "orders": db.scalar(select(func.count()).select_from(Order)) or 0,
            "order_items": db.scalar(select(func.count()).select_from(OrderItem)) or 0,
            "order_status_history": db.scalar(select(func.count()).select_from(OrderStatusHistory))
            or 0,
        }

    with db_session.SessionLocal() as ro_db:
        ro_db.execute(text("SET TRANSACTION READ ONLY"))
        assert (
            ro_db.scalar(text("SELECT version_num FROM alembic_version")) == "0002_checkout_context"
        )
        before = _counts(ro_db)

    conn = db_session.engine.connect()
    outer_tx = conn.begin()
    order_ids: set[UUID] = set()
    user_ids: set[UUID] = set()
    try:
        conn.execute(text("SET LOCAL lock_timeout = '2s'"))
        conn.execute(text("SET LOCAL statement_timeout = '10s'"))
        tx_factory = sessionmaker(
            bind=conn,
            class_=Session,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        with tx_factory() as db:
            db_now = get_database_now(db)
            assert db_now.tzinfo is not None

            # Use real seeded R001 / D0001
            dish = db.get(Dish, "D0001")
            assert dish is not None
            user = User(is_eval=True)
            db.add(user)
            db.flush()
            user_ids.add(user.id)
            profile = UserProfile(
                user_id=user.id,
                city="Bengaluru",
                diet="veg",
                default_budget=Decimal("5000.00"),
            )
            db.add(profile)
            cart = Cart(user_id=user.id, restaurant_id="R001", version=1)
            db.add(cart)
            db.flush()
            auth_user = AuthenticatedUserStub = type(
                "AuthStub",
                (),
                {
                    "user": user,
                    "profile": profile,
                    "allergens": (),
                    "token_id": uuid4(),
                    "user_id": user.id,
                    "is_eval": True,
                    "city": profile.city,
                    "diet": profile.diet,
                    "default_budget": profile.default_budget,
                },
            )()
            _ = AuthenticatedUserStub

            def _make_pg_order(placed_at: datetime) -> Order:
                conf = OrderConfirmation(
                    user_id=user.id,
                    cart_id=cart.id,
                    cart_version=1,
                    restaurant_id="R001",
                    delivery_address="Bengaluru HQ",
                    total=dish.price,
                    requires_extra_approval=False,
                    created_at=placed_at - timedelta(seconds=5),
                    expires_at=placed_at + timedelta(minutes=10),
                    redeemed_at=placed_at,
                )
                db.add(conf)
                db.flush()
                order = Order(
                    user_id=user.id,
                    confirmation_id=conf.id,
                    restaurant_id="R001",
                    delivery_address="Bengaluru HQ",
                    subtotal=dish.price,
                    delivery_fee=Decimal("0.00"),
                    platform_fee=Decimal("0.00"),
                    tax=Decimal("0.00"),
                    total=dish.price,
                    extra_approval_confirmed=False,
                    created_at=placed_at,
                )
                db.add(order)
                db.flush()
                db.add(
                    OrderItem(
                        order_id=order.id,
                        dish_id=dish.id,
                        restaurant_id="R001",
                        dish_name=dish.name,
                        unit_price=dish.price,
                        quantity=1,
                    )
                )
                record_initial_order_status(db, order, occurred_at=placed_at)
                order_ids.add(order.id)
                return order

            # Delayed jump to DELIVERED + repeated tracking (pg_insert ON CONFLICT DO NOTHING)
            o_deliver = _make_pg_order(db_now - timedelta(seconds=310))
            snap1 = track_order(db, auth_user, o_deliver.id, now=db_now, commit=False)
            snap2 = track_order(db, auth_user, o_deliver.id, now=db_now, commit=False)
            assert snap1.status == "DELIVERED"
            assert snap2.status == "DELIVERED"
            assert len(snap1.timeline) == 5 and len(snap2.timeline) == 5

            # Cancel eligible order & verify trigger still protects snapshot fields
            o_cancel = _make_pg_order(db_now - timedelta(seconds=10))
            res = cancel_order(
                db, auth_user, o_cancel.id, reason="PG check", now=db_now, commit=False
            )
            assert res.status == "CANCELLED"
            with pytest.raises(AppError) as exc_info:
                cancel_order(db, auth_user, o_cancel.id, now=db_now, commit=False)
            assert exc_info.value.code == "ALREADY_CANCELLED"

            with pytest.raises(IntegrityError) as trig_err, db.begin_nested():
                db.execute(
                    text("UPDATE order_items SET unit_price = 1.00 WHERE order_id = :oid"),
                    {"oid": o_cancel.id},
                )
            assert trig_err.value.orig.sqlstate == "23514"
    finally:
        try:
            if outer_tx.is_active:
                outer_tx.rollback()
        finally:
            conn.close()

    with db_session.SessionLocal() as verify_db:
        verify_db.execute(text("SET TRANSACTION READ ONLY"))
        assert _counts(verify_db) == before
        if order_ids:
            assert verify_db.scalar(select(func.count()).where(Order.id.in_(order_ids))) == 0
        if user_ids:
            assert verify_db.scalar(select(func.count()).where(User.id.in_(user_ids))) == 0
