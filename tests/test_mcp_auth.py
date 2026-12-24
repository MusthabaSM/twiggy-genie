"""Bearer credentials are checked on every HTTP request, independently of initialization."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import update
from test_mcp_search import bearer, invoke, issue
from test_mcp_search import live as live

from app.core.auth import hash_access_token
from app.models import AuthToken
from app.schemas.search import SearchResult


@pytest.mark.parametrize("auth", [None, "Basic wrong", "Bearer invalid", "Bearer"])
def test_missing_and_bad_auth(live, auth):
    base, _ = live
    with httpx.Client(
        base_url=base, trust_env=False, headers={"Authorization": auth} if auth else {}
    ) as client:
        for path in ("/mcp", "/api/restaurants"):
            response = client.get(path)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
        assert client.post("/mcp", json={}).status_code == 401


def test_expired(live):
    base, factory = live
    token = issue(base)
    with factory.begin() as db:
        db.execute(
            update(AuthToken)
            .where(AuthToken.token_hash == hash_access_token(token))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    r = httpx.post(base + "/mcp", headers=bearer(token), json={}, trust_env=False)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert token not in r.text


def test_signup_and_revoke(live):
    base, _ = live
    r = httpx.post(
        base + "/api/auth/signup",
        trust_env=False,
        json=dict(email="mcp@example.org", password="TestOnly!321", diet="jain", city="Delhi"),
    )
    assert r.status_code == 201
    token = r.json()["token"]
    result = asyncio.run(invoke(base, token, {}))
    data = SearchResult.model_validate(result.structuredContent)
    assert data.city == "Delhi" and data.restaurants
    assert all(d.jain_friendly for s in data.restaurants for d in s.matching_dishes)
    with httpx.Client(base_url=base, headers=bearer(token), trust_env=False) as client:
        assert client.post("/api/auth/logout").status_code == 200
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"


def test_concurrent_users(live):
    base, _ = live
    a = issue(base, "Mumbai", "jain", allergens=["gluten"], budget=600)
    b = issue(base, "Pune", "eggetarian", allergens=["dairy"], budget=700)

    async def fetch():
        return await asyncio.gather(
            *(invoke(base, t, {"diet": "nonveg", "budget": 900}) for t in (a, b, a, b))
        )

    for idx, result in enumerate(asyncio.run(fetch())):
        data = SearchResult.model_validate(result.structuredContent)
        city, cap, excluded = ("Pune", 700, "dairy") if idx % 2 else ("Mumbai", 600, "gluten")
        assert data.restaurants and data.city == city and data.effective_budget == cap
        for shop in data.restaurants:
            assert shop.city == city
            for d in shop.matching_dishes:
                assert excluded not in d.allergens and d.estimated_total <= cap
                assert d.veg_type != "nonveg"
                if not idx % 2:
                    assert d.jain_friendly
