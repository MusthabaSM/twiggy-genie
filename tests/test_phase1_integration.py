"""Phase 1 integration checks. Online tests require explicit development opt-in."""

import logging
import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import configure_mappers

from app.core.config import Settings, settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.main import app
from app.models import (
    Cart,
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
    User,
    UserAllergen,
    UserProfile,
)
from app.services.seed import DATA, catalogue, counts, snapshot

TABLES = {
    "users",
    "user_profiles",
    "auth_tokens",
    "restaurants",
    "dishes",
    "allergens",
    "dish_allergens",
    "user_allergens",
    "carts",
    "cart_items",
    "orders",
    "order_items",
    "order_confirmations",
    "order_status_history",
}


AGENT_TABLES = {
    "chat_sessions",
    "chat_messages",
    "tool_audit_logs",
    "llm_quota_buckets",
    "chat_request_idempotency",
}


def test_shared_metadata_and_session():
    expected_tables = (
        TABLES | AGENT_TABLES | {"shared_orders", "shared_order_members", "shared_order_lines"}
    )
    configure_mappers()
    assert {mapper.local_table.name for mapper in Base.registry.mappers} == expected_tables
    assert set(Base.metadata.tables) == expected_tables
    with SessionLocal() as db:
        assert db.get_bind() is engine
    matches = engine.url == make_url(settings.database_url)
    assert matches


def test_catalogue_from_unrelated_directory(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = Settings(_env_file=None, dataset_dir="data/twiggy_genie_v1")
    assert config.resolved_dataset_dir == DATA
    assert [len(rows) for _, rows in catalogue(config.resolved_dataset_dir)] == [120, 7, 3000, 3133]


@pytest.fixture
def development():
    """Never infer permission from the default app_env or Neon hostname."""
    if os.getenv("TWIGGY_REVIEW_TARGET") != "owner-confirmed-development":
        pytest.skip("Requires explicit confirmation of the root .env development target")
    if (
        "DATABASE_URL" in os.environ
        or settings.app_env != "development"
        or engine.dialect.name != "postgresql"
        or engine.dialect.driver != "psycopg"
        or settings.db_echo
        or not (engine.url.host or "").endswith(".neon.tech")
    ):
        pytest.fail("Unexpected environment for development review")
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        assert db.scalar(text("SELECT version_num FROM alembic_version")) == "0002_checkout_context"


def test_development_startup_and_seed(development, monkeypatch):
    # Isolate the lifespan's logging changes and keep database connection details out of output.
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    for name in ("uvicorn.access", "sqlalchemy.engine"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "propagate", logger.propagate)
    previous = root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with TestClient(app) as client:
            for route, status in [("/health", "ok"), ("/ready", "ready")]:
                response = client.get(route)
                assert response.status_code == 200
                assert response.json()["status"] == status
                assert response.headers["X-Request-ID"]
            with SessionLocal() as db:
                db.execute(text("SET TRANSACTION READ ONLY"))
                assert counts(db) == dict(
                    restaurants=120,
                    dishes=3000,
                    menus_of_25=120,
                    open=111,
                    closed=9,
                    jain=768,
                    spice_zero=430,
                    orphans=0,
                    allergens=7,
                    links=3133,
                )
                assert isinstance(db.get(Dish, "D0001").price, Decimal)
                for model, rows in catalogue(settings.resolved_dataset_dir):
                    table = model.__table__
                    expected = {tuple(row[c.name] for c in table.columns) for row in rows}
                    matches = snapshot(db, table) == expected
                    assert matches, table.name
    finally:
        logging.disable(previous)


def test_development_postgres_guards_and_rollback(development):
    owners = [uuid4() for _ in range(4)]
    cart, preview, order = uuid4(), uuid4(), uuid4()
    with engine.connect() as conn:
        outer = conn.begin()
        try:
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            conn.execute(text("SET LOCAL statement_timeout = '10s'"))

            def reject(statement, state):
                with pytest.raises(IntegrityError) as error, conn.begin_nested():
                    conn.execute(statement)
                assert error.value.orig.sqlstate == state

            now = conn.scalar(select(func.now()))
            assert now.tzinfo is not None
            conn.execute(insert(User), [dict(id=u, is_eval=True) for u in owners])
            diets = ["veg", "jain", "eggetarian", "nonveg"]
            conn.execute(
                insert(UserProfile),
                [
                    dict(user_id=u, city="Bengaluru", diet=d, default_budget=Decimal("2000.01"))
                    for u, d in zip(owners, diets, strict=True)
                ],
            )
            assert set(
                conn.scalars(
                    select(UserProfile.diet).where(
                        UserProfile.user_id.in_(owners),
                        UserProfile.lat.is_(None),
                        UserProfile.lng.is_(None),
                        UserProfile.address.is_(None),
                    )
                )
            ) == set(diets)
            owner = owners[0]
            conn.execute(insert(UserAllergen).values(user_id=owner, allergen_code="egg"))
            reject(insert(UserAllergen).values(user_id=owner, allergen_code="unknown"), "23503")
            conn.execute(insert(Cart).values(id=cart, user_id=owner, restaurant_id="R001"))
            reject(insert(Cart).values(user_id=owner), "23505")
            line = insert(CartItem).values(cart_id=cart, restaurant_id="R001", quantity=1)
            reject(line.values(dish_id="D0026"), "23503")
            conn.execute(line.values(dish_id="D0001"))
            reject(update(CartItem).where(CartItem.cart_id == cart).values(quantity=0), "23514")
            conn.execute(update(CartItem).where(CartItem.cart_id == cart).values(quantity=2))
            conn.execute(update(Cart).where(Cart.id == cart).values(version=Cart.version + 1))
            version = conn.scalar(select(Cart.version).where(Cart.id == cart))
            assert version == 2
            total = Decimal("2000.01")
            expires = now + timedelta(minutes=10)
            confirmation = insert(OrderConfirmation).values(
                id=preview,
                cart_id=cart,
                user_id=owner,
                cart_version=version,
                delivery_address="fixture",
                restaurant_id="R001",
                total=total,
                requires_extra_approval=True,
                expires_at=expires,
            )
            reject(confirmation.values(user_id=owners[1]), "23503")
            reject(confirmation.values(requires_extra_approval=False), "23514")
            reject(confirmation.values(redeemed_at=expires), "23514")
            conn.execute(
                confirmation.values(
                    id=uuid4(), total=Decimal("2000.00"), requires_extra_approval=False
                )
            )
            conn.execute(confirmation.values(redeemed_at=now))
            place = insert(Order).values(
                user_id=owner,
                confirmation_id=preview,
                restaurant_id="R001",
                delivery_address="fixture",
                subtotal=2000,
                delivery_fee=0,
                platform_fee=0,
                tax=Decimal("0.01"),
                total=total,
                extra_approval_confirmed=True,
            )
            reject(place.values(user_id=owners[1]), "23503")
            reject(place.values(total=2001, tax=1), "23503")
            reject(place.values(extra_approval_confirmed=False), "23514")
            conn.execute(place.values(id=order))
            reject(place.values(id=uuid4()), "23505")
            stored = conn.scalar(select(Order.total).where(Order.id == order))
            assert isinstance(stored, Decimal) and stored == total
            conn.execute(
                insert(OrderItem).values(
                    order_id=order,
                    dish_id="D0001",
                    restaurant_id="R001",
                    quantity=2,
                    unit_price=1000,
                    dish_name="fixture",
                )
            )
            reject(
                update(OrderItem).where(OrderItem.order_id == order).values(unit_price=1), "23514"
            )
            reject(delete(OrderItem).where(OrderItem.order_id == order), "23514")
            reject(
                update(Order).where(Order.id == order).values(subtotal=1999, delivery_fee=1),
                "23514",
            )
            event = insert(OrderStatusHistory).values(order_id=order)
            conn.execute(event.values(status="PLACED"))
            cancel = update(Order).where(Order.id == order).values(status="CANCELLED")
            reject(cancel, "23514")
            conn.execute(cancel.values(cancelled_at=now))
            conn.execute(event.values(status="CANCELLED"))
            reject(event.values(status="CANCELLED"), "23505")
        finally:
            outer.rollback()
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        assert db.scalar(select(User.id).where(User.id.in_(owners))) is None
        assert db.get(Order, order) is None
        assert db.get(OrderConfirmation, preview) is None
        assert db.get(Cart, cart) is None
