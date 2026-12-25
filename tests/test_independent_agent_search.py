"""Compare recommendations against raw v1 rows without using application ETA or pricing."""

import json
import math
from decimal import Decimal

import pytest
from test_independent_agent_support import ROOT, add, answer, call, codes, scenario
from test_independent_agent_support import independent_db as independent_db
from test_independent_agent_support import lab as lab

from app.agent.constraints import extract_constraints, merge_constraints, resolve_option_reference


def expected_options():
    root = ROOT / "data" / "twiggy_genie_v1"
    shops = {
        r["id"]: r
        for r in json.loads((root / "restaurants.json").read_text("utf8"))
        if r["city"] == "Bengaluru" and r["is_open"]
    }
    expected = {}
    for dish in json.loads((root / "dishes.json").read_text("utf8")):
        shop = shops.get(dish["restaurant_id"])
        if (
            not shop
            or dish["veg_type"] != "veg"
            or "peanut" in dish["allergens"]
            or dish["price"] >= 300
            or dish["spice_level"] < 4
        ):
            continue
        a, b = map(math.radians, (12.9680, shop["lat"]))
        dlon = math.radians(shop["lng"] - 77.5871)
        arc = math.acos(math.sin(a) * math.sin(b) + math.cos(a) * math.cos(b) * math.cos(dlon))
        eta = dish["prep_minutes"] + math.ceil(arc * 6371 * 1.3 * 60 / 25)
        if eta <= 30:
            expected[dish["id"]] = (shop, dish, eta)
    return expected


@scenario
async def test_recommendations_match_source_and_references(lab):
    events = await lab.live_search()
    rendered = answer(events)
    options = lab.row().display_context_json["options"]
    expected = expected_options()
    assert len(options) == len(expected) == 4 and {o["dish_id"] for o in options} == set(expected)
    for option in options:
        key = option["dish_id"]
        shop, dish, eta = expected[key]
        assert option["is_open"] and option["restaurant_id"] == shop["id"]
        assert option["eta_minutes"] == eta and option["spice_level"] == dish["spice_level"]
        assert Decimal(option["estimated_total"]) == dish["price"]
        line = next(line for line in rendered.splitlines() if key in line)
        assert f"Restaurant rating: {shop['rating']:.1f}/5" in line
        assert f"Dish rating: {dish['rating']:.1f}/5" in line
        assert f"₹{dish['price']:.2f}" in line and f"ETA: {eta} min" in line
    for ref, want in [
        ("first", options[0]),
        ("second", options[1]),
        ("fastest", min(options, key=lambda o: expected[o["dish_id"]][2])),
        ("cheapest", min(options, key=lambda o: expected[o["dish_id"]][1]["price"])),
    ]:
        resolved, _ = resolve_option_reference(f"add the {ref} one", options)
        assert resolved == want
        await lab.turn(f"Add the {ref} one", add(want["dish_id"]))
        prompt = lab.model.recorded_calls[-2]["messages"][-1].text
        assert f"Resolved option reference: dish_id={want['dish_id']}" in prompt
        assert (await lab.cart())["items"][0]["dish_id"] == want["dish_id"]
        await lab.mcp("add_to_cart", mode="clear")


@scenario
async def test_resolved_choice_cannot_be_substituted(lab):
    await lab.live_search()
    first, second = lab.row().display_context_json["options"][:2]
    await lab.turn("Add the first one", add(second["dish_id"]))
    current = await lab.cart()
    assert current["is_empty"] or current["items"][0]["dish_id"] == first["dish_id"]


@scenario
async def test_duplicate_name_requires_clarification(lab):
    await lab.live_search()
    matches = [
        o
        for o in lab.row().display_context_json["options"]
        if o["dish_name"] == "Kadai Paneer (Regular)"
    ]
    assert len({m["restaurant_id"] for m in matches}) >= 2
    events = await lab.turn("Add the Kadai Paneer")
    assert events[-1].state == "AWAITING_CLARIFICATION"
    assert all(m["dish_id"] in answer(events) for m in matches)
    assert (await lab.cart())["is_empty"]


@scenario
async def test_no_match_and_read_only(lab):
    await lab.login()
    events = await lab.turn(
        "Find spicy vegetarian options under ₹1", (call("search_restaurants"), add()), ""
    )
    assert "READ_ONLY_TURN_GUARD" in codes(events)
    assert events[-1].state == "AWAITING_CLARIFICATION" and "No open options" in answer(events)
    assert lab.row().display_context_json["options"] == [] and (await lab.cart())["is_empty"]


@scenario
async def test_model_cannot_contradict_verified_price(lab):
    await lab.login()
    text = "D2114 costs ₹1.00 and takes one minute."
    events = await lab.turn(
        "Find Mysore Masala Dosa",
        call("search_restaurants", query="Mysore Masala Dosa", limit=20),
        text,
    )
    options = lab.row().display_context_json["options"]
    d2114 = next(o for o in options if o["dish_id"] == "D2114" and Decimal(o["price"]) == 272)
    rendered = answer(events)
    assert text not in rendered, "False model price and ETA reached the response"
    d2114_line = next(line for line in rendered.splitlines() if "D2114" in line)
    assert "₹272.00" in d2114_line and f"ETA: {d2114['eta_minutes']} min" in d2114_line
    assert "₹1.00" not in rendered and "one minute" not in rendered.lower()


@pytest.mark.parametrize(
    ("phrase", "low", "high"),
    [
        ("spicy", 4, None),
        ("not spicy", None, 1),
        ("spice level 0", 0, 0),
        ("spice level 3", 3, 3),
        ("minimum spice 2", 2, None),
    ],
)
def test_spice_and_strict_money(phrase, low, high):
    delta = extract_constraints(f"{phrase}, under ₹300.50 within 30 minutes")
    assert (delta.min_spice_level, delta.max_spice_level) == (low, high)
    assert delta.budget == Decimal("300.49") and delta.max_eta_minutes == 30
    assert extract_constraints("up to ₹300.50").budget == Decimal("300.50")
    assert merge_constraints({"min_spice_level": 4}, extract_constraints("not spicy")) == {
        "max_spice_level": 1
    }


@scenario
async def test_model_must_not_relax_temporary_diet(lab):
    await lab.login(diet="nonveg")
    await lab.turn("Find vegetarian dishes", call("search_restaurants"))
    assert lab.row().constraints_json["diet"] == "veg"
    await lab.turn("Add D0002", add("D0002", diet="nonveg"))
    assert (await lab.cart())["is_empty"], "A nonveg line was added under a vegetarian request"


@scenario
async def test_temporary_allergen_list(lab):
    await lab.login()
    await lab.turn("Find vegetarian food without gluten and peanuts", call("search_restaurants"))
    await lab.turn("Add D0010", add("D0010"))
    assert (await lab.cart())["is_empty"], "Peanut exclusion lost in coordinated list"
