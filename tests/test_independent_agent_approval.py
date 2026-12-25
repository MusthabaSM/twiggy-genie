"""Independent approval, secret separation and failure recovery exercises."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_independent_agent_support import answer, call, codes, scenario
from test_independent_agent_support import independent_db as independent_db
from test_independent_agent_support import lab as lab

from app.agent.errors import AgentError, McpTransportError
from app.agent.mcp_client import McpToolClient
from app.models import ChatSession, OrderConfirmation, UserProfile


async def pending(h):
    await h.login()
    await h.mcp("add_to_cart", dish_id="D2114")
    return await h.preview()


@pytest.mark.parametrize(("quantities", "total"), [((2, 3, 2), 2000), ((1, 5, 1), 2001)])
@scenario
async def test_boundaries_restart_and_replay(lab, quantities, total):
    await lab.login(budget=3000)
    for key, qty in zip(["D0001", "D0005", "D0009"], quantities, strict=True):
        await lab.mcp("add_to_cart", dish_id=key, quantity=qty)
    action = await lab.preview()
    row = lab.row()
    assert row.pending_total == total and row.pending_requires_extra_approval == (total > 2000)
    with lab.factory() as db:
        conf = db.scalar(select(OrderConfirmation).where(OrderConfirmation.user_id == lab.uid))
        assert str(conf.id) not in row.pending_confirmation_id_enc
        assert str(conf.id) not in str(
            lab.store.get_session_detail(user_id=lab.uid, conversation_id=lab.cid)
        )
    lab.restart()
    second = action.model_copy(update={"type": "confirm_high_value"})
    assert "APPROVAL_MISMATCH" in codes(await lab.turn(action=second))
    events = await lab.turn(action=action)
    if total > 2000:
        assert events[-1].state == "AWAITING_EXTRA_APPROVAL" and not lab.orders()
        assert lab.row().pending_extra_approval_token_enc
        assert "APPROVAL_MISMATCH" in codes(await lab.turn(action=action))
        assert not lab.orders()
        events = await lab.turn(action=second)
    assert events[-1].state == "ORDER_PLACED" and not lab.model.recorded_calls
    assert "APPROVAL_MISSING" in codes(await lab.turn(action=action))
    (order,) = lab.orders()
    assert order.total == total and order.extra_approval_confirmed == (total > 2000)
    assert lab.row().active_order_id == order.id
    assert (await lab.cart())["is_empty"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("expire", "APPROVAL_EXPIRED"),
        ("edit", "CART_MODIFIED"),
        ("address", "ADDRESS_CHANGED"),
        ("restart", "APPROVAL_MISSING"),
        ("reject", "APPROVAL_MISSING"),
    ],
)
@scenario
async def test_invalidations(lab, change, expected):
    action = await pending(lab)
    if change == "expire":
        with lab.factory.begin() as db:
            db.get(ChatSession, lab.cid).pending_expires_at = datetime.now(UTC) - timedelta(
                minutes=1
            )
    elif change == "edit":
        await lab.mcp("add_to_cart", dish_id="D2114")
    elif change == "address":
        with lab.factory.begin() as db:
            db.get(UserProfile, lab.uid).address = "Alternate test delivery point"
    elif change == "restart":
        await lab.turn("Start over")
    else:
        await lab.turn(action=action.model_copy(update={"type": "reject_preview"}))
    events = await lab.turn(action=action)
    assert expected in codes(events), codes(events)
    assert not lab.orders() and not (await lab.cart())["is_empty"]
    assert lab.row().pending_confirmation_id_enc is None


@scenario
async def test_profile_budget_tightened_after_preview(lab):
    action = await pending(lab)
    with lab.factory.begin() as db:
        db.get(UserProfile, lab.uid).default_budget = 200
    events = await lab.turn(action=action)
    assert not lab.orders() and codes(events)
    assert lab.row().pending_preview_ref is None
    assert (await lab.cart())["items"][0]["quantity"] == 1


@scenario
async def test_wrong_session_or_owner(lab):
    action = await pending(lab)
    original = lab.cid
    lab.cid = None
    assert "APPROVAL_MISSING" in codes(await lab.turn(action=action))
    other = await lab.preview()
    assert action.preview_ref != other.preview_ref
    assert "APPROVAL_MISMATCH" in codes(await lab.turn(action=action))
    assert not lab.orders()
    await lab.login()
    lab.cid = original
    with pytest.raises(AgentError) as failure:
        await lab.turn(action=action)
    assert failure.value.code == "SESSION_NOT_FOUND"
    assert not lab.orders()


@scenario
async def test_model_cannot_place_and_conditional_yes_is_not_consent(lab):
    action = await pending(lab)
    events = await lab.turn(
        "Yes, but only if delivery takes ten minutes",
        call("place_order", confirmation_id=str(uuid4())),
        "Is ten minutes required?",
    )
    assert "TOOL_NOT_PERMITTED" in codes(events) and not lab.orders()
    exposed = lab.model.recorded_calls[-1]["tool_names"]
    assert len(exposed) == 7 and "place_order" not in exposed
    assert lab.row().pending_preview_ref is None and "?" in answer(events)
    assert "APPROVAL_MISSING" in codes(await lab.turn(action=action))


@scenario
async def test_rejection_cannot_be_overridden_by_button(lab):
    action = await pending(lab)
    await lab.turn("No, do not place this order.", action=action)
    assert not lab.orders(), "Conflicting approval and explicit refusal placed an order"


@scenario
async def test_negative_cancellation_cannot_be_overridden(lab):
    action = await pending(lab)
    await lab.turn(action=action)
    (order,) = lab.orders()
    await lab.turn("Do not cancel my order.", call("cancel_order", order_id=str(order.id)))
    tracked = await lab.mcp("track_order", order_id=str(order.id))
    assert tracked["status"] != "CANCELLED", "Negative instruction still cancelled the order"


@scenario
async def test_duplicate_submission_during_approval(lab):
    action = await pending(lab)
    stream = lab.stream(action=action)
    assert (await anext(stream)).type == "message_start"
    try:
        with pytest.raises(AgentError) as failure:
            await lab.turn(action=action)
        assert failure.value.code == "TURN_CONFLICT"
        finish = [ev async for ev in stream]
        assert finish[-1].state == "ORDER_PLACED"
    finally:
        await stream.aclose()
    assert len(lab.orders()) == 1 and lab.row().active_turn_id is None


@scenario
async def test_interrupted_after_commit(lab):
    action = await pending(lab)
    original = McpToolClient.call_tool
    names = []

    async def lost_reply(client, name, *args, **kwargs):
        result = await original(client, name, *args, **kwargs)
        names.append(name)
        if name == "place_order":
            assert result.ok
            raise McpTransportError()
        return result

    lab.patch.setattr(McpToolClient, "call_tool", lost_reply)
    events = await lab.turn(action=action)
    assert "PLACE_ORDER_AMBIGUOUS" in codes(events) and names[-2:] == ["place_order", "view_cart"]
    assert "APPROVAL_MISSING" in codes(await lab.turn(action=action))
    assert names.count("place_order") == 1 and len(lab.orders()) == 1
    assert lab.row().active_turn_id is None and (await lab.cart())["is_empty"]


@scenario
async def test_cancelled_consumer_releases_lease(lab):
    action = await pending(lab)
    entered = asyncio.Event()
    original = McpToolClient.call_tool

    async def pause(client, name, *args, **kwargs):
        if name == "place_order":
            entered.set()
            await asyncio.Event().wait()
        return await original(client, name, *args, **kwargs)

    lab.patch.setattr(McpToolClient, "call_tool", pause)
    task = asyncio.create_task(lab.turn(action=action))
    await asyncio.wait_for(entered.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = lab.row()
    assert not lab.orders() and row.active_turn_id is None
    assert row.pending_confirmation_id_enc is None
    assert row.state not in {"AWAITING_CONFIRMATION", "AWAITING_EXTRA_APPROVAL"}, row.state
