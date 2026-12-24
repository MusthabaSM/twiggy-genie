"""Only use a private in-memory connection. Never import the live session factory."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Cart,
    CartItem,
    Dish,
    DishAllergen,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    User,
    UserAllergen,
)
from app.services.seed import counts, seed_database


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.commit()
        cfg = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        command.check(cfg)
        # End Alembic's outer transaction so each session owns its commits.
        conn.commit()
        with Session(conn) as session:
            yield session
    engine.dispose()


def test_reseed(db):
    first = seed_database(db)
    db.add(User(is_eval=True))
    db.commit()
    second = seed_database(db)
    assert first["inserted"] == dict(restaurants=120, dishes=3000, allergens=7, dish_allergens=3133)
    assert not any(second["inserted"].values())
    assert first["verified"] == second["verified"] == counts(db)
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_rollback(db):
    from app.models import Allergen

    db.add(Allergen(code="unexpected"))
    db.commit()
    with pytest.raises(ValueError, match="allergens"):
        seed_database(db)
    assert db.scalar(select(Restaurant.id)) is None
    assert db.scalar(select(Allergen.code)) == "unexpected"


def reject(db, obj):
    with pytest.raises(IntegrityError), db.begin_nested():
        db.add(obj)
        db.flush()


def test_dish_checks(db):
    seed_database(db)
    for change in [
        dict(spice_level=-1),
        dict(spice_level=6),
        dict(price=-1),
        dict(jain_friendly=True, veg_type="egg"),
        dict(restaurant_id="R999"),
    ]:
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(update(Dish).where(Dish.id == "D0001").values(**change))
    db.execute(update(Dish).where(Dish.id == "D0001").values(spice_level=0))


def test_allergens(db):
    seed_database(db)
    assert set(
        db.scalars(select(DishAllergen.allergen_code).where(DishAllergen.dish_id == "D0003"))
    ) == {"gluten", "tree_nut"}
    reject(db, DishAllergen(dish_id="D0003", allergen_code="gluten"))
    reject(db, DishAllergen(dish_id="D0001", allergen_code="unknown"))
    reject(db, UserAllergen(user_id=uuid4(), allergen_code="egg"))


def test_ownership_and_checkout(db):
    seed_database(db)
    a, b = uuid4(), uuid4()
    db.add_all([User(id=u, is_eval=True) for u in (a, b)])
    db.flush()
    cart = Cart(user_id=a, restaurant_id="R001")
    db.add(cart)
    db.flush()
    reject(db, Cart(user_id=a))
    reject(db, CartItem(cart_id=cart.id, dish_id="D0026", restaurant_id="R001", quantity=1))
    db.add(CartItem(cart_id=cart.id, dish_id="D0001", restaurant_id="R001", quantity=1))
    db.flush()
    now = datetime.now(UTC)
    preview = dict(
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id="R001",
        delivery_address="test",
        total=2001,
        expires_at=now + timedelta(minutes=10),
        created_at=now,
    )
    reject(db, OrderConfirmation(**preview, user_id=b, requires_extra_approval=True))
    reject(db, OrderConfirmation(**preview, user_id=a, requires_extra_approval=False))
    confirmation = OrderConfirmation(
        **preview, user_id=a, requires_extra_approval=True, redeemed_at=now + timedelta(seconds=1)
    )
    db.add(confirmation)
    db.flush()
    values = dict(
        confirmation_id=confirmation.id,
        restaurant_id="R001",
        delivery_address="test",
        total=2001,
        subtotal=2001,
        delivery_fee=0,
        tax=0,
        platform_fee=0,
    )
    reject(db, Order(**values, user_id=a, extra_approval_confirmed=False))
    reject(db, Order(**values, user_id=b, extra_approval_confirmed=True))
    order = Order(**values, user_id=a, extra_approval_confirmed=True)
    db.add(order)
    db.flush()
    reject(db, Order(**values, user_id=a, extra_approval_confirmed=True))
    db.add(
        OrderItem(
            order_id=order.id,
            dish_id="D0001",
            restaurant_id="R001",
            dish_name="test",
            unit_price=2001,
            quantity=1,
        )
    )
    db.flush()
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(update(OrderItem).values(unit_price=1))
