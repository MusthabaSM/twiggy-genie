"""Additional Phase 5B.6 corrective regression tests (leaves Codex's suite independent)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_independent_agent_support import Harness, add, answer, call, codes, local_app
from test_independent_agent_support import independent_db as independent_db
from test_order_concurrency import commerce_pg as commerce_pg

from app.agent.constraints import (
    classify_turn_permissions,
    extract_constraints,
    is_cancellation_authorized,
    parse_approval_text,
)
from app.agent.state import ApprovalAction
from app.schemas.chat import ChatStreamRequest
from app.services.agent_store import DatabaseQuotaLimiter


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("Yes", "approve"),
        ("Confirm my order", "approve"),
        ("No", "reject"),
        ("Do not order", "reject"),
        ("Don't place it", "other"),
        ("Yes, but change the quantity", "other"),
        ("What happens if I say yes?", "other"),
        ("Not yet", "other"),
        ("Cancel that confirmation", "other"),
        ("Yes, actually no", "other"),
        ("No, don't order it", "other"),
    ],
)
def test_explicit_consent_phrase_matrix(phrase: str, expected: str) -> None:
    assert parse_approval_text(phrase) == expected


def test_chat_stream_request_rejects_mixed_message_and_action() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        ChatStreamRequest(
            message="No, do not place this order.",
            approval_action=ApprovalAction(type="confirm_order", preview_ref=uuid4()),
        )
    with pytest.raises(ValueError, match="exactly one"):
        ChatStreamRequest(message="   ", approval_action=None)


@pytest.mark.parametrize(
    ("phrase", "allowed"),
    [
        ("Cancel my order", True),
        ("Do not cancel my order", False),
        ("Don't cancel", False),
        ("What happens if I cancel?", False),
        ("Can I cancel this?", False),
        ("Tell me the cancellation policy", False),
        ("Actually keep the order", False),
    ],
)
def test_cancellation_authorization_matrix(phrase: str, allowed: bool) -> None:
    assert is_cancellation_authorized(phrase) is allowed


def test_coordinated_allergens_and_all_seven_categories() -> None:
    assert set(extract_constraints("No peanuts or gluten.").exclude_allergens) == {
        "peanut",
        "gluten",
    }
    assert set(extract_constraints("Without gluten, peanuts and dairy.").exclude_allergens) == {
        "gluten",
        "peanut",
        "dairy",
    }
    assert extract_constraints("I'm allergic to peanuts.").exclude_allergens == ["peanut"]
    assert extract_constraints("Make it vegetarian.").diet == "veg"
    assert extract_constraints("Keep it Jain.").diet == "jain"
    assert extract_constraints("No egg please.").exclude_allergens == ["egg"]
    all_seven = extract_constraints(
        "Avoid dairy, gluten, soy, peanuts, tree nuts, eggs and shellfish."
    ).exclude_allergens
    assert set(all_seven) == {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}


@pytest.mark.parametrize(
    ("phrase", "expected_budget"),
    [
        ("Increase my budget to ₹600.", Decimal("600.00")),
        ("Raise it to 600.", Decimal("600.00")),
        ("Change my budget to 500.", Decimal("500.00")),
        ("Set the budget to ₹450.", Decimal("450.00")),
        ("Actually keep it under ₹250.", Decimal("249.99")),
    ],
)
def test_explicit_budget_correction_forms(phrase: str, expected_budget: Decimal) -> None:
    delta = extract_constraints(phrase)
    assert delta.budget == expected_budget
    assert delta.explicit_budget_change is True


@pytest.mark.parametrize(
    ("phrase", "allow_mut", "allow_preview"),
    [
        ("Preview my order.", False, True),
        ("Show me the total.", False, True),
        ("Before ordering, tell me the cost.", False, True),
        ("Just show me what is in the cart.", False, False),
        ("Don't change anything, show the preview.", False, True),
        ("How much would two cost?", False, False),
        ("What would happen if I removed this?", False, False),
        ("Can you show my order before placing it?", False, True),
        ("Add this and show me the preview.", True, True),
    ],
)
def test_turn_permission_classifier_matrix(
    phrase: str, allow_mut: bool, allow_preview: bool
) -> None:
    perms = classify_turn_permissions(phrase)
    assert perms.allow_cart_mutation is allow_mut
    assert perms.allow_preview is allow_preview


def test_factual_integrity_blocks_fabricated_dish_rating_status_and_cart(
    independent_db, monkeypatch
) -> None:
    async def run() -> None:
        async with local_app(independent_db, monkeypatch) as app:
            lab = Harness(app, independent_db, monkeypatch)
            await lab.login()
            await lab.mcp("add_to_cart", dish_id="D2114")

            # Hostile prose claims fabricated dish D9999, wrong total ₹1.00, and fake order placed.
            evs = await lab.turn(
                "Check my current cart items and tell me how it looks",
                call("view_cart"),
                "Order placed! D9999 total is ₹1.00 and rated 4.9/5.",
            )
            txt = answer(evs)
            assert "D9999" not in txt
            assert "₹1.00" not in txt
            assert "Order placed!" not in txt
            assert "₹272.00" in txt
            assert "D2114" in txt

            # Contradictory button+refusal inside ApprovalGate returns CONTRADICTORY_CONSENT.
            action = await lab.preview()
            evs_mix = await lab.turn("No, do not place this order.", action=action)
            assert "CONTRADICTORY_CONSENT" in codes(evs_mix)
            assert not lab.orders()

            # Read-only question cannot turn into cancel_order even after placing.
            await lab.turn(action=action)
            (order,) = lab.orders()
            evs_pol = await lab.turn(
                "Tell me the cancellation policy.",
                call("cancel_order", order_id=str(order.id)),
            )
            assert "CANCELLATION_NOT_AUTHORIZED" in codes(evs_pol)
            assert (await lab.mcp("track_order", order_id=str(order.id)))["status"] != "CANCELLED"
            _ = add

    asyncio.run(run())


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata", "America/Los_Angeles"])
def test_postgres_three_timezones_preview_and_quota(commerce_pg, monkeypatch, zone: str) -> None:
    from sqlalchemy import event

    engine = create_engine(commerce_pg.url, connect_args={"options": f"-c timezone={zone}"})
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)

    async def run() -> None:
        async with local_app(factory, monkeypatch) as app:
            lab = Harness(app, factory, monkeypatch)
            await lab.login()
            await lab.mcp("add_to_cart", dish_id="D2114")
            action = await lab.preview()
            lab.restart()
            evs = await lab.turn(action=action)
            assert len(lab.orders()) == 1 and evs[-1].state == "ORDER_PLACED", zone

    try:
        asyncio.run(run())
    finally:
        engine.dispose()

    # Cross-zone shared quota (UTC, Asia/Kolkata, America/Los_Angeles share 1 slot in same minute).
    user = uuid4()

    def freeze_clock(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(
            "clock_timestamp()", "TIMESTAMPTZ '2039-03-15 00:30:00+00'"
        ), parameters

    outcomes: list[str] = []
    for tz in ("UTC", "Asia/Kolkata", "America/Los_Angeles"):
        eng_q = create_engine(commerce_pg.url, connect_args={"options": f"-c timezone={tz}"})
        event.listen(eng_q, "before_cursor_execute", freeze_clock, retval=True)
        try:
            lim = DatabaseQuotaLimiter(
                sessionmaker(eng_q), global_rpm=12, global_rpd=450, user_rpm=1
            )
            try:
                lim.acquire_request_slot(user_id=user)
                outcomes.append("ok")
            except Exception as exc:
                outcomes.append(getattr(exc, "code", type(exc).__name__))
        finally:
            eng_q.dispose()
    assert outcomes == ["ok", "PROVIDER_RATE_LIMITED", "PROVIDER_RATE_LIMITED"]
