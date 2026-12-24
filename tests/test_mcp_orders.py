"""Official MCP client against isolated, pre-existing simulated orders."""

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_mcp_cart import call, connect
from test_mcp_search import issue
from test_mcp_search import live as live

from app.core.auth import authenticate_access_token
from app.models import Cart, Dish, Order, OrderConfirmation, OrderItem, OrderStatusHistory
from app.schemas.orders import CancelOrderResult, TrackOrderResult
from app.services.orders import (
    get_database_now,
    record_initial_order_status,
    stage_thresholds_seconds,
)


def seeded_order(db, user, stage="PLACED", *, seconds_before=0):
    """Insert a historical two-portion fixture for a fresh user. No checkout logic."""
    placed = get_database_now(db) - timedelta(
        seconds=stage_thresholds_seconds()[stage] - seconds_before
    )
    dish = db.get(Dish, "D0001")
    total = dish.price * 2
    cart = Cart(user_id=user.user_id, version=2, created_at=placed)
    db.add(cart)
    db.flush()
    confirmation = OrderConfirmation(
        user_id=user.user_id,
        cart_id=cart.id,
        cart_version=1,
        restaurant_id=dish.restaurant_id,
        delivery_address="Simulated delivery point",
        total=total,
        requires_extra_approval=False,
        created_at=placed - timedelta(seconds=1),
        expires_at=placed + timedelta(minutes=5),
        redeemed_at=placed,
    )
    db.add(confirmation)
    db.flush()
    order = Order(
        user_id=user.user_id,
        restaurant_id=dish.restaurant_id,
        confirmation_id=confirmation.id,
        delivery_address=confirmation.delivery_address,
        subtotal=total,
        delivery_fee=0,
        platform_fee=0,
        tax=0,
        total=total,
        created_at=placed,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderItem(
            order_id=order.id,
            restaurant_id=dish.restaurant_id,
            dish_id=dish.id,
            dish_name=dish.name,
            unit_price=dish.price,
            quantity=2,
        )
    )
    record_initial_order_status(db, order, occurred_at=placed)
    return order.id


def owner_order(live, stage="PLACED"):
    base, factory = live
    token = issue(base)
    with factory.begin() as db:
        key = seeded_order(db, authenticate_access_token(token, db), stage)
    return token, key


async def error(client, tool, args, code):
    result = await client.call_tool(tool, args)
    assert result.isError
    assert result.structuredContent == json.loads(result.content[0].text)
    failure = result.structuredContent["error"]
    assert failure["code"] == code
    assert "Traceback" not in str(failure)
    return failure


def persisted(db, key, expected):
    order = db.get(Order, key)
    assert order.status == expected[-1]
    assert (order.cancelled_at is not None) == (expected[-1] == "CANCELLED")
    events = db.scalars(select(OrderStatusHistory).where(OrderStatusHistory.order_id == key)).all()
    by_stage = {event.status: event for event in events}
    assert len(events) == len(expected) and set(by_stage) == set(expected)
    times = [by_stage[stage].created_at for stage in expected]
    assert times == sorted(times)
    assert db.get(OrderItem, (key, "D0001")).quantity == 2
    return by_stage


@pytest.mark.parametrize("stage", ["PLACED", "ACCEPTED"])
def test_sdk_track_cancel_once(live, stage):
    base, factory = live
    token, key = owner_order(live, stage)
    args = {"order_id": str(key)}
    expected = ["PLACED"] if stage == "PLACED" else ["PLACED", "ACCEPTED"]

    async def flow():
        async with connect(base, token) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            for name in ("track_order", "cancel_order"):
                schema = tools[name].inputSchema
                assert schema["required"] == ["order_id"]
                assert set(schema["properties"]) == (
                    {"order_id", "reason"} if name == "cancel_order" else {"order_id"}
                )
                assert tools[name].annotations.destructiveHint == (name == "cancel_order")
            tracked = await call(client, "track_order", args, TrackOrderResult)
            assert tracked.order_id == key and tracked.status == stage and tracked.can_cancel
            assert (
                tracked.restaurant.id == "R001"
                and tracked.delivery_address == "Simulated delivery point"
            )
            assert (
                tracked.estimate.estimated_eta_minutes > 0 and tracked.estimate.uses_city_fallback
            )
            assert [e.status for e in tracked.timeline] == expected
            assert len(tracked.items) == 1
            line = tracked.items[0]
            assert (line.dish_id, line.quantity, line.unit_price) == ("D0001", 2, 343)
            assert tracked.subtotal == tracked.total == line.line_total == 686
            assert tracked.delivery_fee == tracked.platform_fee == tracked.tax == 0
            request = dict(args, reason="  Changed plans  ")
            cancelled = await call(client, "cancel_order", request, CancelOrderResult)
            assert cancelled.order_id == key and cancelled.reason == "Changed plans"
            assert not cancelled.already_cancelled
            repeat = await error(
                client, "cancel_order", dict(args, reason="new"), "ALREADY_CANCELLED"
            )
            assert repeat["details"]["reason"] == cancelled.reason
            assert repeat["details"]["already_cancelled"] is True
            final = await call(client, "track_order", args, TrackOrderResult)
            assert final.is_terminal and not final.can_cancel and final.status == "CANCELLED"
            assert final.cancelled_at == cancelled.cancelled_at and final.items == tracked.items
            assert [e.status for e in final.timeline] == [*expected, "CANCELLED"]

    asyncio.run(flow())
    with factory() as db:
        assert persisted(db, key, [*expected, "CANCELLED"])["CANCELLED"].reason == "Changed plans"


@pytest.mark.parametrize("stage", ["PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"])
def test_late_cancel_persists_elapsed_stages(live, stage):
    base, factory = live
    token, key = owner_order(live, stage)
    args = {"order_id": str(key)}
    stages = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    expected = stages[: stages.index(stage) + 1]

    async def flow():
        async with connect(base, token) as client:
            denied = await error(client, "cancel_order", args, "CANCELLATION_NOT_ELIGIBLE")
            assert denied["details"]["status"] == stage
            with factory() as db:
                persisted(db, key, expected)
            current = await call(client, "track_order", args, TrackOrderResult)
            assert current.status == stage and not current.can_cancel
            assert current.is_terminal == (stage == "DELIVERED")
            assert [e.status for e in current.timeline] == expected

    asyncio.run(flow())


def test_order_privacy_and_arguments(live):
    base, factory = live
    _, key = owner_order(live)
    other = issue(base)

    async def flow():
        async with connect(base, other) as client:
            for tool in ("track_order", "cancel_order"):
                args = {"order_id": str(key)}
                hidden = await error(client, tool, args, "ORDER_NOT_FOUND")
                unknown = await error(client, tool, {"order_id": str(uuid4())}, "ORDER_NOT_FOUND")
                assert {k: v for k, v in hidden.items() if k != "request_id"} == {
                    k: v for k, v in unknown.items() if k != "request_id"
                }
                assert "details" not in hidden and str(key) not in str(hidden)
                await error(client, tool, {"order_id": "bad"}, "INVALID_ORDER_ID")
                for bad in (
                    {},
                    dict(args, user_id="forged"),
                    dict(args, now=0),
                    dict(args, commit=False),
                    {"order_id": 42},
                ):
                    await error(client, tool, bad, "VALIDATION_ERROR")
            await error(client, "cancel_order", dict(args, reason="x" * 251), "VALIDATION_ERROR")
            await error(client, "track_order", dict(args, reason="ignored"), "VALIDATION_ERROR")

    asyncio.run(flow())
    with factory() as db:
        persisted(db, key, ["PLACED"])
