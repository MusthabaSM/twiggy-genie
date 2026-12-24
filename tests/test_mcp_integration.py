"""Phase 2.5A isolated integration tests: stock REST router and /mcp/ no-redirect behavior."""

from __future__ import annotations

import httpx
from test_mcp_search import live as live  # noqa: F401

from app.main import create_app


def test_stock_app_registers_restaurants_router_and_rejects_mcp_trailing_slash(live) -> None:
    """Uses the real create_app() (without test router patching) on isolated SQLite."""
    base, _ = live
    stock_app = create_app()
    assert "/api/restaurants" in stock_app.openapi()["paths"]

    with httpx.Client(base_url=base, trust_env=False, follow_redirects=False) as client:
        # Unauthenticated /api/restaurants -> 401
        unauth = client.get("/api/restaurants")
        assert unauth.status_code == 401
        assert unauth.headers["www-authenticate"] == "Bearer"

        # Eval token works on /api/restaurants
        tok_resp = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        )
        assert tok_resp.status_code == 200
        token = tok_resp.json()["token"]
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        }
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

        # Exact /mcp works without redirect
        exact = client.post("/mcp", headers=headers, json=payload)
        assert exact.status_code == 200
        assert "location" not in exact.headers

        # Trailing slash /mcp/ returns intentional JSON 404 (no 307 redirect)
        for method in ("POST", "GET", "DELETE"):
            slash = client.request(
                method,
                "/mcp/",
                headers={**headers, "X-Request-ID": "req-slash-check"},
                json=payload if method == "POST" else None,
            )
            assert slash.status_code == 404
            assert "location" not in slash.headers
            assert slash.headers.get("x-request-id") == "req-slash-check"
            assert slash.json()["error"]["code"] == "HTTP_404"
            assert slash.json()["error"]["request_id"] == "req-slash-check"

        # /mcp/mcp remains unavailable
        nested = client.post("/mcp/mcp", headers=headers, json=payload)
        assert nested.status_code == 404
