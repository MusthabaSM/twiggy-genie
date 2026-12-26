"""Replay the live incident and challenge tool proposals with authoritative state checks."""

from decimal import Decimal

import pytest
from sqlalchemy import select
from test_independent_agent_support import add, answer, call, codes, scenario
from test_independent_agent_support import independent_db as independent_db
from test_independent_agent_support import lab as lab

from app.models import Cart, ToolAuditLog


@scenario
async def test_live_sequence(lab):
    await lab.live_search()
    third = await lab.turn("Add D2114 please.", add(), call("preview_order"))
    assert third[-1].state == "AWAITING_CONFIRMATION"
    before = await lab.cart()
    assert before["total"] == "272.00" and before["effective_budget"] == "299.99"
    with lab.factory() as db:
        row = db.scalar(select(Cart).where(Cart.user_id == lab.uid))
        assert row.constraint_budget == Decimal("299.99") and row.constraint_max_eta_minutes == 30
        assert row.constraint_diet == "veg" and "peanut" in row.constraint_excluded_allergens
    requests = len(lab.model.recorded_calls)
    fourth = await lab.turn("Make it two.")
    assert len(lab.model.recorded_calls) == requests
    assert "BUDGET_EXCEEDED" in codes(fourth) and "BUDGET_EXCEEDED" in answer(fourth)
    assert await lab.cart() == before
    assert lab.row().pending_preview_ref is None
    fifth = await lab.turn(
        "Preview my order please.", add(mode="set", quantity=1), call("preview_order", budget=600)
    )
    assert "PREVIEW_ONLY_TURN_GUARD" in codes(fifth)
    assert await lab.cart() == before
    assert lab.row().pending_total == Decimal("272.00")
    with lab.factory() as db:
        assert (
            db.scalar(
                select(ToolAuditLog.id).where(
                    ToolAuditLog.turn_id == fifth[0].turn_id,
                    ToolAuditLog.tool_name == "add_to_cart",
                )
            )
            is None
        )


@scenario
async def test_llm_quantity_cannot_overspend(lab):
    await lab.live_search()
    await lab.turn("Add D2114 please.", add())
    before = await lab.cart()
    events = await lab.turn("Add another portion of D2114", add(quantity=1, budget=600))
    assert "BUDGET_EXCEEDED" in codes(events)
    assert await lab.cart() == before


@pytest.mark.parametrize(
    "request_text",
    [
        "Preview my order please.",
        "Preview my order, do not change quantities.",
        "Show my order preview.",
    ],
)
@scenario
async def test_preview_cannot_shrink_or_clear(lab, request_text):
    await lab.login()
    await lab.mcp("add_to_cart", dish_id="D2114", quantity=2)
    before = await lab.cart()
    assert before["total"] == "544.00"
    events = await lab.turn(
        request_text,
        call("preview_order", budget="299.99"),
        (add(mode="set", quantity=1), call("add_to_cart", mode="clear")),
        call("preview_order"),
    )
    assert await lab.cart() == before, codes(events)
    assert codes(events).count("PREVIEW_ONLY_TURN_GUARD") == 2
    assert lab.row().pending_total == Decimal("544.00")


@pytest.mark.parametrize(
    "proposed",
    [
        {"budget": "600.00", "quantity": 2},
        {"budget": "600.00", "max_eta_minutes": 90, "diet": "nonveg"},
    ],
)
@scenario
async def test_looser_model_fields_never_replace_session_constraints(lab, proposed):
    await lab.live_search()
    events = await lab.turn("Add D2114 please.", add(**proposed))
    current = await lab.cart()
    if proposed.get("quantity") == 2:
        # H-06 blocks silent quantity inflation pre-MCP (strictly stronger than BUDGET_EXCEEDED).
        assert current["is_empty"] and bool(
            {"BUDGET_EXCEEDED", "CART_MUTATION_NOT_AUTHORIZED"} & set(codes(events))
        ), current["total"]
    else:
        saved = current["order_constraints"]
        assert (saved["budget"], saved["max_eta_minutes"], saved["diet"]) == ("299.99", 30, "veg")


@scenario
async def test_preview_must_preserve_conversation_cap(lab):
    await lab.live_search()
    await lab.mcp("add_to_cart", dish_id="D2114", quantity=2)
    events = await lab.turn("Preview my order please.", call("preview_order", budget="600"))
    assert "BUDGET_EXCEEDED" in codes(events) and lab.row().pending_preview_ref is None


@pytest.mark.parametrize(
    "correction", ["Actually raise my budget to ₹600.", "Actually my budget is ₹600."]
)
@scenario
async def test_explicit_correction_still_enforces_profile(lab, correction):
    await lab.live_search()
    await lab.turn("Add D2114 please.", add())
    events = await lab.turn(
        correction,
        call("add_to_cart", mode="set_constraints", budget=600, reset_order_constraints=True),
    )
    assert not codes(events)
    assert lab.row().constraints_json["budget"] == "600.00"
    assert (await lab.cart())["effective_budget"] == "600.00"
    await lab.turn("Make it two.")
    assert (await lab.cart())["total"] == "544.00"
    events = await lab.turn(
        "Set my budget to ₹1000 and add another.", add(budget=1000, reset_order_constraints=True)
    )
    assert "BUDGET_EXCEEDED" in codes(events)
    assert (await lab.cart())["total"] == "544.00"


@scenario
async def test_profile_restrictions_survive_reset(lab):
    await lab.login(allergens=["peanut"])
    for key, code in [
        ("D0002", "DIET_VIOLATION"),
        ("D0010", "ALLERGEN_VIOLATION"),
        ("D0301", "CLOSED_RESTAURANT"),
    ]:
        events = await lab.turn(f"Add {key}", add(key, diet="nonveg", reset_order_constraints=True))
        assert code in codes(events)
        assert (await lab.cart())["is_empty"]


@scenario
async def test_quantity_context_increment_and_ambiguity(lab):
    await lab.login(budget=3000)
    empty = await lab.turn("Make it two.")
    assert empty[-1].state == "AWAITING_CLARIFICATION" and "Which dish" in answer(empty)
    assert not lab.model.recorded_calls
    await lab.turn("Add D0001", add("D0001"))
    await lab.turn("Add two more", add("D0001", quantity=2))
    assert (await lab.cart())["items"][0]["quantity"] == 3
    changed = await lab.turn("Make it two.")
    assert "quantity to 2" in answer(changed)
    assert (await lab.cart())["total"] == "686.00"
    await lab.turn("Add D0005", add("D0005"))
    before = await lab.cart()
    ambiguous = await lab.turn("Make it two.")
    assert ambiguous[-1].state == "AWAITING_CLARIFICATION"
    assert await lab.cart() == before


@pytest.mark.parametrize("missing", ["pizza", "D0005", "masala fries"])
@scenario
async def test_remove_absent_item(lab, missing):
    await lab.login()
    await lab.mcp("add_to_cart", dish_id="D0001")
    before = await lab.cart()
    response = await lab.turn(f"Remove the {missing} please")
    assert await lab.cart() == before, answer(response)
    assert response[-1].state == "AWAITING_CLARIFICATION"


@scenario
async def test_eta_is_preserved(lab):
    await lab.login()
    await lab.turn("Add D2114 within 20 minutes", add())
    before = await lab.cart()
    assert before["eta_minutes"] == 19
    events = await lab.turn("Make it two.")
    assert "ETA_EXCEEDED" in codes(events) and await lab.cart() == before


@scenario
async def test_paneer_replacement_and_rollback(lab):
    await lab.login(city="Hyderabad", budget=1200)
    await lab.turn("Add D0079 under ₹1000", add("D0079"))
    before = await lab.cart()
    assert before["effective_budget"] == "999.99"
    failed = await lab.turn(
        "Replace with D0076", add("D0076", mode="replace", replace_dish_id="D0079", quantity=20)
    )
    assert "BUDGET_EXCEEDED" in codes(failed) and await lab.cart() == before
    await lab.turn(
        "Replace paneer with something less spicy",
        add("D0076", mode="replace", replace_dish_id="D0079"),
    )
    after = await lab.cart()
    assert after["version"] == before["version"] + 1 and after["effective_budget"] == "999.99"
    assert after["items"][0]["spice_level"] < before["items"][0]["spice_level"]


@scenario
async def test_reset_and_explicit_clear(lab):
    await lab.live_search()
    await lab.turn("Add D2114", add())
    before = await lab.cart()
    events = await lab.turn("Start over")
    assert not lab.row().constraints_json and not lab.row().display_context_json
    assert "kept" in answer(events) and await lab.cart() == before
    await lab.turn("Start over and clear my cart")
    assert (await lab.cart())["is_empty"]
