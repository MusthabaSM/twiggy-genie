"""Bounded model use, transaction lifetime, recovery and turn deadline probes."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_independent_agent_support import add, call, codes, scenario
from test_independent_agent_support import independent_db as independent_db
from test_independent_agent_support import lab as lab

from app.agent import orchestrator
from app.agent.errors import ProviderRateLimitError, ProviderTimeoutError
from app.agent.mcp_client import McpToolClient
from app.agent.providers.mock import MockTurnScript
from app.core.config import settings
from app.models import ChatSession, LlmQuotaBucket
from app.services import agent_store
from app.services.agent_store import DatabaseQuotaLimiter


def metered(lab, minute):
    stamp = datetime(2035, 1, 2, 10, minute, tzinfo=UTC)
    lab.patch.setattr(agent_store, "_db_now", lambda db: stamp)
    lab.restart(quota=DatabaseQuotaLimiter(lab.factory, global_rpm=12, global_rpd=450, user_rpm=6))
    return stamp


def requests(lab, stamp):
    with lab.factory() as db:
        key = f"user:{lab.uid}:rpm:{stamp:%Y%m%dT%H%M}"
        return db.get(LlmQuotaBucket, key).request_count


@scenario
async def test_six_calls_can_block_normal_preview(lab):
    await lab.login()
    stamp = metered(lab, 1)
    await lab.turn("Find dosa", call("search_restaurants", query="Dosa"), "Here are the options.")
    await lab.turn("Show the menu for R085", call("get_menu", restaurant_id="R085"), "Menu shown.")
    await lab.turn("Add D2114", add(), "Added.")
    assert len(lab.model.recorded_calls) == requests(lab, stamp) == 6
    await lab.turn("Make it two.")
    before = await lab.cart()
    assert before["total"] == "544.00"
    events = await lab.turn("Preview my order please.", call("preview_order"))
    assert "PROVIDER_RATE_LIMITED" in codes(events)
    assert requests(lab, stamp) == len(lab.model.recorded_calls) == 6
    assert not lab.row().active_turn_id and await lab.cart() == before
    lab.patch.setattr(agent_store, "_db_now", lambda db: stamp + timedelta(minutes=1))
    retry = await lab.turn("Preview my order please.")
    assert retry[-1].state == "AWAITING_CONFIRMATION"


@pytest.mark.parametrize(
    ("kind", "attempts", "code"),
    [("timeout", 2, "PROVIDER_TIMEOUT"), ("limited", 1, "PROVIDER_RATE_LIMITED")],
)
@scenario
async def test_bounded_attempt_accounting(lab, kind, attempts, code):
    await lab.login()
    stamp = metered(lab, 2 if kind == "timeout" else 3)
    failure = ProviderTimeoutError() if kind == "timeout" else ProviderRateLimitError()
    scripts = [MockTurnScript(events=(), raise_error=failure) for _ in range(3)]
    events = await lab.turn("Find dosa", *scripts)
    assert code in codes(events)
    assert requests(lab, stamp) == attempts == len(lab.model.recorded_calls)
    assert lab.row().active_turn_id is None


@scenario
async def test_post_write_failure_no_replay(lab):
    await lab.login()
    stamp = metered(lab, 4)
    events = await lab.turn(
        "Add D2114", add(), MockTurnScript(events=(), raise_error=ProviderTimeoutError())
    )
    assert "PROVIDER_TIMEOUT" in codes(events)
    assert requests(lab, stamp) == 2 and len(lab.model.recorded_calls) == 2
    assert any(e.type == "cart_updated" for e in events)
    assert (await lab.cart())["total"] == "272.00" and not lab.row().active_turn_id


@scenario
async def test_no_db_connection_held_while_waiting_and_close(lab):
    await lab.login()
    stream = lab.stream("Tell me about the menu")
    event = await anext(stream)
    lab.cid = event.conversation_id
    try:
        assert lab.factory.kw["bind"].pool.checkedout() == 0
        assert lab.row().active_turn_id == event.turn_id
    finally:
        await stream.aclose()
    assert lab.row().active_turn_id is None
    assert (await lab.turn("View cart"))[-1].state == "IDLE"


@scenario
async def test_remaining_budget_before_provider(lab):
    await lab.login()
    assert (
        settings.agent_turn_deadline_seconds == 120 and settings.agent_cleanup_reserve_seconds == 15
    )
    lab.restart(turn_deadline_seconds=18, cleanup_reserve_seconds=15)
    events = await lab.turn("Find dosa")
    assert "PROVIDER_TIMEOUT" in codes(events) and not lab.model.recorded_calls
    assert lab.row().active_turn_id is None


@scenario
async def test_resumed_turn_past_deadline_cannot_mutate(lab):
    await lab.login()
    await lab.mcp("add_to_cart", dish_id="D2114")
    before = await lab.cart()
    # Advance only run_turn's monotonic clock while its event consumer is paused.
    elapsed = 0.0
    clock = SimpleNamespace(time=lambda: elapsed)
    lab.patch.setattr(
        orchestrator,
        "asyncio",
        SimpleNamespace(get_running_loop=lambda: clock, sleep=asyncio.sleep),
    )
    stream = lab.stream("Make it two.")
    lab.cid = (await anext(stream)).conversation_id
    elapsed = 121.0
    events = [event async for event in stream]
    assert lab.row().active_turn_id is None
    assert await lab.cart() == before, f"Expired turn still modified cart, errors {codes(events)}"


@scenario
async def test_expired_preview_hidden_on_reload(lab):
    await lab.login()
    await lab.mcp("add_to_cart", dish_id="D2114")
    await lab.preview()
    with lab.factory.begin() as db:
        db.get(ChatSession, lab.cid).pending_expires_at = datetime.now(UTC) - timedelta(seconds=5)
    lab.restart()
    restored = lab.store.get_session_detail(user_id=lab.uid, conversation_id=lab.cid)
    assert restored["pending_preview"] is None, "Expired approval offered for restoration"


@scenario
async def test_deterministic_path_after_exception(lab):
    await lab.login()
    original = McpToolClient.call_tool

    async def fail(*args, **kwargs):
        raise RuntimeError("injected interruption")

    lab.patch.setattr(McpToolClient, "call_tool", fail)
    stream = lab.stream("Make it two.")
    lab.cid = (await anext(stream)).conversation_id
    with pytest.raises((RuntimeError, ExceptionGroup)) as caught:
        await anext(stream)
    assert "injected interruption" in repr(caught.value)
    assert lab.row().active_turn_id is None
    lab.patch.setattr(McpToolClient, "call_tool", original)
    assert (await lab.turn("Make it two."))[-1].state == "AWAITING_CLARIFICATION"
