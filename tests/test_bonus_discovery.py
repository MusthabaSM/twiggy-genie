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
    ],
)
def test_unsupported_phrases_are_not_rewritten(phrase):
    assert discovery_query(phrase) is None


def test_discovery_runs_real_mcp_search_without_mutation(tmp_path, monkeypatch):
    lunch = datetime(2026, 12, 27, 7, 0, tzinfo=UTC)
    monkeypatch.setattr(bonus_discovery, "meal_period", lambda _: meal_period(lunch))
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
                    "budget": 400,
                },
            ).json()["token"]
            headers = {"Authorization": f"Bearer {token}"}
            cart = client.get("/api/cart", headers=headers).json()

            for payload in ({"craving": "veg dosa kaattu, ₹600 varai, egg illama"}, {}):
                response = client.post("/api/discovery", headers=headers, json=payload)
                assert response.status_code == 200, response.text
                assert response.headers["cache-control"] == "no-store"
                body = response.json()
                search = body["search"]
                assert body["period"] == (None if payload else "lunch")
                assert search["city"] == "Bengaluru"
                assert Decimal(search["effective_budget"]) == 400
                assert search["restaurants"]
                for shop in search["restaurants"]:
                    assert shop["is_open"] and shop["city"] == "Bengaluru"
                    for dish in shop["matching_dishes"]:
                        assert dish["veg_type"] == "veg" and "peanut" not in dish["allergens"]
                        assert dish["eta_minutes"] > 0 and Decimal(dish["estimated_total"]) <= 400
                        if payload:
                            assert "egg" not in dish["allergens"]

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
