"""IST and multilingual discovery through authenticated local MCP."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from starlette.testclient import TestClient
from test_chat_stream import _build_test_app

from app.api import bonus_discovery
from app.services.bonus_language import discovery_query
from app.services.meal_period import meal_period


@pytest.mark.parametrize(
    ("hour", "minute", "label"),
    [
        (0, 0, "late-night"),
        (4, 59, "late-night"),
        (5, 0, "breakfast"),
        (10, 59, "breakfast"),
        (11, 0, "lunch"),
        (16, 0, "evening snacks"),
        (19, 0, "dinner"),
        (22, 59, "dinner"),
        (23, 0, "late-night"),
    ],
)
def test_meal_boundaries(hour, minute, label):
    local_as_utc = datetime(2026, 12, 27, hour, minute, tzinfo=UTC)
    assert meal_period(local_as_utc - timedelta(hours=5, minutes=30))[0] == label


@pytest.mark.parametrize(
    "phrase",
    [
        "Find 2 jain dosa under ₹400 without peanuts, dairy",
        "2 jain dosa dikhao, ₹400 se kam, peanuts, dairy ke bina",
        "2 jain dosa kaattu, ₹400 kulla, peanuts, dairy illama",
    ],
)
def test_preserves_meaning(phrase):
    query = discovery_query(phrase)
    assert query is not None
    assert (query.query, query.quantity, query.diet) == ("dosa", 2, "jain")
    assert query.budget == Decimal("399.99")
    assert query.exclude_allergens == ["dairy", "peanut"]
    assert query.open_only


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Find veg dosa up to ₹300.01", "300.01"),
        ("Veg dosa dikhao, ₹300.01 tak", "300.01"),
        ("Veg dosa kaattu, ₹300.01 varai", "300.01"),
    ],
)
def test_inclusive_and_decimal(text, amount):
    assert discovery_query(text).budget == Decimal(amount)


@pytest.mark.parametrize(
    "phrase",
    [
        "Find 0 dosa",
        "Find 51 dosa",
        "Find dosa under ₹0",
        "Find dosa under ₹3.999",
        "Find dosa without peanuts and fish",
        "Find dosa and place my order",
        "Don't find veg dosa",
        "Find dosa; cancel the order",
        "Find a restaurant",
        "Dosa dikhao, ₹500 se kam, ₹600 tak",
        "Dosa dikhao, zyada teekha nahi, spicy",
        "Dosa kaattu, peanuts illama illa",
        "Dosa dikhao, ₹300 se kam nahi",
        "Dosa kaattu, 1500 min kulla",
        "Dosa dikhao, 0 min ke andar",
        "Dosa kaattu, ₹499.999 kulla",
    ],
)
def test_unsupported_phrases_are_not_rewritten(phrase):
    assert discovery_query(phrase) is None


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        (
            "do jain dosa dikhao, Rs 550 se kam, peanuts aur dairy ke bina, "
            "25 min ke andar, zyada teekha nahi",
            ("jain", Decimal("549.99"), 25, None, 2, ["dairy", "peanut"]),
        ),
        (
            "rendu veg dosa kaattu, ₹600 varai, kaaram vendam, 30 mins kulla, eggs illama",
            ("veg", Decimal("600"), 30, None, 0, ["egg"]),
        ),
        (
            "do dosa dikhao, teekha, 35 minutes ke andar, egg ke bina",
            (None, None, 35, 4, None, ["egg"]),
        ),
    ],
)
def test_realistic_mixed_language_constraints(phrase, expected):
    filters = discovery_query(phrase)
    assert filters is not None and filters.query == "dosa" and filters.quantity == 2
    assert (
        filters.diet,
        filters.budget,
        filters.max_eta_minutes,
        filters.min_spice_level,
        filters.max_spice_level,
        filters.exclude_allergens,
    ) == expected


def test_discovery_runs_real_mcp_search_without_mutation(tmp_path, monkeypatch):
    instant = datetime(2026, 12, 27, 7, 0, tzinfo=UTC)
    monkeypatch.setattr(bonus_discovery, "meal_period", lambda _: meal_period(instant))
    engine, _, app, _, _, _, provider = _build_test_app(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            assert client.post("/api/discovery", json={}).status_code == 401
            assert (
                client.post(
                    "/api/discovery", headers={"Authorization": "Bearer invalid"}, json={}
                ).status_code
                == 401
            )
            token = client.post(
                "/api/eval/token",
                json={
                    "city": "Bengaluru",
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "budget": 600,
                },
            ).json()["token"]
            headers = {"Authorization": f"Bearer {token}"}
            cart = client.get("/api/cart", headers=headers).json()

            mixed = [
                (
                    "do veg dosa dikhao, ₹601 se kam, peanuts aur eggs ke bina, "
                    "30 min ke andar, zyada teekha nahi",
                    None,
                ),
                (
                    "rendu veg dosa kaattu, ₹600 kulla, egg illama, "
                    "30 min kulla, romba kaaram venam",
                    None,
                ),
            ]
            for craving, period in [
                *mixed,
                *(
                    (None, period)
                    for period in (
                        "breakfast",
                        "lunch",
                        "evening snacks",
                        "dinner",
                        "late-night",
                    )
                ),
            ]:
                if period:
                    local_hour = {
                        "breakfast": 8,
                        "lunch": 13,
                        "evening snacks": 17,
                        "dinner": 20,
                        "late-night": 23,
                    }[period]
                    instant = datetime(2026, 12, 27, local_hour, tzinfo=UTC) - timedelta(
                        hours=5, minutes=30
                    )
                payload = {"craving": craving}
                response = client.post("/api/discovery", headers=headers, json=payload)
                assert response.status_code == 200, response.text
                assert response.headers["cache-control"] == "no-store"
                body = response.json()
                search = body["search"]
                assert body["period"] == period
                assert search["city"] == "Bengaluru"
                cap = Decimal("599.99") if craving and "kaattu" in craving else Decimal("600")
                assert Decimal(search["effective_budget"]) == cap
                assert search["quantity"] == (2 if craving else 1)
                assert search["restaurants"]
                for shop in search["restaurants"]:
                    assert shop["is_open"] and shop["city"] == "Bengaluru"
                    for dish in shop["matching_dishes"]:
                        assert dish["veg_type"] == "veg" and "peanut" not in dish["allergens"]
                        assert dish["eta_minutes"] > 0 and Decimal(dish["estimated_total"]) <= cap
                        if craving:
                            assert "egg" not in dish["allergens"]
                            assert dish["spice_level"] <= 2 and dish["eta_minutes"] <= 30
                            assert Decimal(dish["estimated_total"]) == Decimal(dish["price"]) * 2
                        else:
                            terms = meal_period(instant)[1]
                            assert any(
                                term in dish["name"].lower() or term in shop["name"].lower()
                                for term in terms
                            )

            empty = client.post(
                "/api/discovery", headers=headers, json={"craving": "Find idli under ₹1"}
            )
            assert empty.status_code == 200 and empty.json()["search"]["restaurants"] == []
            assert (
                client.post(
                    "/api/discovery", headers=headers, json={"craving": "Find idli and place order"}
                ).status_code
                == 422
            )
            assert client.get("/api/cart", headers=headers).json() == cart
            assert client.get("/api/orders", headers=headers).json()["orders"] == []
            assert not provider.recorded_calls
    finally:
        engine.dispose()
