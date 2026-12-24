"""Real checkout races on independent PostgreSQL backends in a fresh test cluster."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_menu_cart import edit, identity
from test_order_concurrency import across_deadline, race
from test_order_concurrency import commerce_pg as commerce_pg

from app.core.exceptions import AppError
from app.models import (
    Cart,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
    Restaurant,
    UserProfile,
)
from app.schemas.checkout import PlaceOrderInput, PlaceOrderResult
from app.services.cart import view_cart
from app.services.checkout import place_order, preview_order
from app.services.orders import get_database_now


def setup_preview(engine):
    with Session(engine, expire_on_commit=False) as db, db.begin():
        user = identity(db)
        edit(db, user, "D0001")
        return user, preview_order(db, user)


def redeem(db, user, preview):
    return place_order(db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)))


def assert_purchase(db, user, expected, preview):
    (order,) = db.scalars(select(Order).where(Order.user_id == user.user_id)).all()
    assert order.id == expected.order_id and order.confirmation_id == preview.confirmation_id
    assert order.status == "PLACED" and order.total == preview.total
    assert db.get(OrderConfirmation, order.confirmation_id).redeemed_at is not None
    lines = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    assert [(i.dish_id, i.quantity, i.unit_price) for i in lines] == [
        (i.dish_id, i.quantity, i.unit_price) for i in preview.items
    ]
    assert db.scalars(
        select(OrderStatusHistory.status).where(OrderStatusHistory.order_id == order.id)
    ).all() == ["PLACED"]


def assert_unspent(db, user, preview):
    assert db.get(OrderConfirmation, preview.confirmation_id).redeemed_at is None
    assert db.scalar(select(Order.id).where(Order.user_id == user.user_id)) is None
    assert not view_cart(db, user).is_empty


def test_one_redemption_and_immutable_snapshot(commerce_pg):
    user, preview = setup_preview(commerce_pg)

    def submit(db):
        return redeem(db, user, preview)

    results = race(commerce_pg, submit, submit)
    (winner,) = [r for r in results if isinstance(r, PlaceOrderResult)]
    assert [r.code for r in results if isinstance(r, AppError)] == ["CONFIRMATION_ALREADY_USED"]
    with Session(commerce_pg) as db:
        assert_purchase(db, user, winner, preview)
        cart = view_cart(db, user)
        assert cart.is_empty and cart.version == preview.cart_version + 1
        for stmt in (
            update(OrderItem).where(OrderItem.order_id == winner.order_id).values(quantity=2),
            update(Order).where(Order.id == winner.order_id).values(subtotal=350, total=350),
        ):
            with pytest.raises(IntegrityError, match="immutable order snapshot"), db.begin_nested():
                db.execute(stmt)
        db.expire_all()
        assert_purchase(db, user, winner, preview)


def test_checkout_races_with_increment(commerce_pg):
    user, preview = setup_preview(commerce_pg)
    order, edit_result = race(
        commerce_pg, lambda db: redeem(db, user, preview), lambda db: edit(db, user, "D0001")
    )
    assert edit_result.changed
    with Session(commerce_pg) as db:
        current = view_cart(db, user)
        if isinstance(order, AppError):
            assert order.code == "CART_MODIFIED"
            assert_unspent(db, user, preview)
            assert current.items[0].quantity == 2 and current.version == preview.cart_version + 1
        else:
            assert_purchase(db, user, order, preview)
            assert order.items[0].quantity == 1
            assert current.items[0].quantity == 1 and current.version == preview.cart_version + 2


def test_two_previews_cannot_buy_same_cart_twice(commerce_pg):
    with Session(commerce_pg, expire_on_commit=False) as db, db.begin():
        user = identity(db)
        edit(db, user, "D0001")
    first, second = race(
        commerce_pg, lambda db: preview_order(db, user), lambda db: preview_order(db, user)
    )
    assert (
        first.cart_version == second.cart_version
        and first.confirmation_id != second.confirmation_id
    )
    outputs = race(
        commerce_pg, lambda db: redeem(db, user, first), lambda db: redeem(db, user, second)
    )
    (ok,) = [i for i, result in enumerate(outputs) if isinstance(result, PlaceOrderResult)]
    assert outputs[1 - ok].code in {"CART_EMPTY", "CART_MODIFIED"}
    previews = [first, second]
    with Session(commerce_pg) as db:
        assert_purchase(db, user, outputs[ok], previews[ok])
        assert db.get(OrderConfirmation, previews[1 - ok].confirmation_id).redeemed_at is None
        assert view_cart(db, user).is_empty


@pytest.mark.parametrize("blocked", ["cart", "confirmation", "profile", "dish", "restaurant"])
def test_expiration_while_waiting_for_lock(commerce_pg, blocked):
    user, preview = setup_preview(commerce_pg)
    with Session(commerce_pg) as db, db.begin():
        deadline = get_database_now(db) + timedelta(seconds=2)
        db.get(OrderConfirmation, preview.confirmation_id).expires_at = deadline
    stmt = {
        "cart": select(Cart.id).where(Cart.id == preview.cart_id),
        "confirmation": select(OrderConfirmation.id).where(
            OrderConfirmation.id == preview.confirmation_id
        ),
        "profile": select(UserProfile.user_id).where(UserProfile.user_id == user.user_id),
        "dish": select(Dish.id).where(Dish.id == preview.items[0].dish_id),
        "restaurant": select(Restaurant.id).where(Restaurant.id == preview.restaurant_id),
    }[blocked]
    outcome = across_deadline(commerce_pg, stmt, deadline, lambda db: redeem(db, user, preview))
    with Session(commerce_pg) as db:
        if isinstance(outcome, PlaceOrderResult):
            assert_purchase(db, user, outcome, preview)
            assert view_cart(db, user).is_empty
            pytest.fail(f"After {blocked} lock wait, expired checkout committed and cleared cart")
        assert outcome.code == "CONFIRMATION_EXPIRED"
        assert_unspent(db, user, preview)


def test_concurrent_owners(commerce_pg):
    with Session(commerce_pg, expire_on_commit=False) as db, db.begin():
        a, b = identity(db), identity(db)
    left, right = race(
        commerce_pg, lambda db: edit(db, a, "D0001"), lambda db: edit(db, b, "D0005")
    )
    assert left.cart.cart_id != right.cart.cart_id
    first, second = race(
        commerce_pg, lambda db: preview_order(db, a), lambda db: preview_order(db, b)
    )
    assert [first.items[0].dish_id, second.items[0].dish_id] == ["D0001", "D0005"]
    denied = race(commerce_pg, lambda db: redeem(db, a, second), lambda db: redeem(db, b, first))
    assert [r.code for r in denied] == ["CONFIRMATION_INVALID", "CONFIRMATION_INVALID"]
    orders = race(commerce_pg, lambda db: redeem(db, a, first), lambda db: redeem(db, b, second))
    with Session(commerce_pg) as db:
        assert_purchase(db, a, orders[0], first)
        assert_purchase(db, b, orders[1], second)
        assert view_cart(db, a).is_empty and view_cart(db, b).is_empty
