"""Isolated tests for auth, profiles, POST /api/eval/token, shared auth contract, and MCP hook."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.responses import JSONResponse

from app.core.auth import AuthenticationError, authenticate_access_token, hash_access_token
from app.core.config import settings
from app.core.locations import CITY_FALLBACK_COORDINATES
from app.db.session import get_db
from app.main import create_app
from app.models import Allergen, AuthToken, User, UserAllergen, UserProfile
from app.services.auth import rate_limiter

ALL_ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
ALL_DIETS = ("veg", "jain", "eggetarian", "nonveg")
ALL_CITIES = ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune")


@pytest.fixture
def isolated_db():
    """Isolated in-memory SQLite DB migrated to Alembic head (StaticPool for TestClient threads)."""
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(test_engine, "connect")
    def _enable_fk(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with test_engine.connect() as conn:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()

    testing_session_local = sessionmaker(
        bind=test_engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    with testing_session_local() as seed_db:
        for code in ALL_ALLERGENS:
            seed_db.add(Allergen(code=code))
        seed_db.commit()

    yield testing_session_local
    test_engine.dispose()


@pytest.fixture
def client(isolated_db, monkeypatch: pytest.MonkeyPatch):
    rate_limiter.reset()
    monkeypatch.setattr(settings, "auth_rate_limit_per_minute", 1000)
    monkeypatch.setattr(settings, "eval_token_rate_limit_per_minute", 1000)

    def _override_get_db():
        db = isolated_db()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    rate_limiter.reset()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_signup_creates_argon2id_hash_and_hashed_token(client: TestClient, isolated_db) -> None:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": "  Alice@Example.COM ",
            "password": "StrongPassword!123",
            "full_name": "Alice",
            "city": "bengaluru",
            "diet": "veg",
            "allergens": ["peanut", "peanut", "dairy"],
            "default_budget": 600,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    raw_token = body["token"]
    assert body["token_type"] == "bearer"
    assert body["profile"]["email"] == "alice@example.com"
    assert body["profile"]["is_eval"] is False
    assert body["profile"]["city"] == "Bengaluru"
    assert body["profile"]["allergens"] == ["dairy", "peanut"]
    assert body["profile"]["uses_fallback_coordinates"] is True
    assert Decimal(str(body["profile"]["default_budget"])) == Decimal("600.00")
    assert "StrongPassword!123" not in resp.text

    with isolated_db() as db:
        user = db.scalar(select(User).where(User.email == "alice@example.com"))
        assert user is not None
        assert user.password_hash is not None
        assert user.password_hash.startswith("$argon2id$")
        assert "StrongPassword!123" not in user.password_hash

        stored_token = db.scalar(select(AuthToken).where(AuthToken.user_id == user.id))
        assert stored_token is not None
        assert stored_token.token_hash != raw_token
        assert stored_token.token_hash == hash_access_token(raw_token)
        assert len(stored_token.token_hash) == 64


def test_signup_duplicate_email_returns_409(client: TestClient) -> None:
    payload = {
        "email": "dup@example.com",
        "password": "Password123!",
        "city": "Delhi",
        "diet": "nonveg",
    }
    first = client.post("/api/auth/signup", json=payload)
    assert first.status_code == 201

    second = client.post("/api/auth/signup", json={**payload, "email": "DUP@example.com"})
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "EMAIL_EXISTS"


def test_login_success_and_invalid_credentials(client: TestClient) -> None:
    client.post(
        "/api/auth/signup",
        json={
            "email": "bob@example.com",
            "password": "BobSecretPassword!1",
            "city": "Mumbai",
            "diet": "eggetarian",
        },
    )

    ok_resp = client.post(
        "/api/auth/login",
        json={"email": "BOB@example.com", "password": "BobSecretPassword!1"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["token"]
    assert ok_resp.json()["profile"]["email"] == "bob@example.com"

    wrong_pw = client.post(
        "/api/auth/login",
        json={"email": "bob@example.com", "password": "WrongPassword"},
    )
    assert wrong_pw.status_code == 401
    assert wrong_pw.headers.get("WWW-Authenticate") == "Bearer"
    assert wrong_pw.json()["error"]["message"] == "Invalid email or password."

    unknown_email = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword"},
    )
    assert unknown_email.status_code == 401
    assert unknown_email.json()["error"]["message"] == "Invalid email or password."


def test_logout_revokes_only_active_token(client: TestClient) -> None:
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": "carol@example.com",
            "password": "CarolPassword!1",
            "city": "Chennai",
            "diet": "jain",
        },
    )
    token_a = signup.json()["token"]
    login = client.post(
        "/api/auth/login",
        json={"email": "carol@example.com", "password": "CarolPassword!1"},
    )
    token_b = login.json()["token"]

    logout = client.post("/api/auth/logout", headers=_auth_header(token_a))
    assert logout.status_code == 200
    assert logout.json() == {"status": "logged_out"}

    revoked_check = client.get("/api/profile", headers=_auth_header(token_a))
    assert revoked_check.status_code == 401
    assert revoked_check.headers.get("WWW-Authenticate") == "Bearer"
    assert token_a not in revoked_check.text

    still_valid = client.get("/api/profile", headers=_auth_header(token_b))
    assert still_valid.status_code == 200


def test_missing_malformed_invalid_and_expired_tokens(client: TestClient, isolated_db) -> None:
    for headers in [
        {},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer not-a-real-token-xyz"},
    ]:
        resp = client.get("/api/profile", headers=headers)
        assert resp.status_code == 401
        assert resp.headers.get("WWW-Authenticate") == "Bearer"
        assert "not-a-real-token-xyz" not in resp.text

    eval_resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Pune"},
    )
    token = eval_resp.json()["token"]
    with isolated_db() as db:
        row = db.scalar(select(AuthToken).where(AuthToken.token_hash == hash_access_token(token)))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    expired = client.get("/api/profile", headers=_auth_header(token))
    assert expired.status_code == 401
    assert expired.headers.get("WWW-Authenticate") == "Bearer"
    assert token not in expired.text


def test_profile_retrieve_and_update(client: TestClient) -> None:
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": "dev@example.com",
            "password": "DevPassword!1",
            "city": "Pune",
            "diet": "veg",
            "allergens": ["soy"],
            "default_budget": 400,
        },
    )
    token = signup.json()["token"]

    updated = client.patch(
        "/api/profile",
        headers=_auth_header(token),
        json={
            "full_name": "Dev User",
            "address": "12 MG Road",
            "city": "hyderabad",
            "lat": 17.4065,
            "lng": 78.4772,
            "diet": "jain",
            "allergens": ["tree_nut", "gluten", "tree_nut"],
            "default_budget": 850.50,
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["full_name"] == "Dev User"
    assert body["address"] == "12 MG Road"
    assert body["city"] == "Hyderabad"
    assert body["uses_fallback_coordinates"] is False
    assert body["effective_lat"] == pytest.approx(17.4065)
    assert body["diet"] == "jain"
    assert body["allergens"] == ["gluten", "tree_nut"]
    assert Decimal(str(body["default_budget"])) == Decimal("850.50")

    cleared = client.patch(
        "/api/profile",
        headers=_auth_header(token),
        json={"default_budget": None, "lat": None, "lng": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["default_budget"] is None
    assert cleared.json()["uses_fallback_coordinates"] is True


@pytest.mark.parametrize(
    "bad_patch",
    [
        {"diet": "vegan"},
        {"allergens": ["sesame"]},
        {"city": "Atlantis"},
        {"lat": 12.97},
        {"default_budget": -1},
        {"city": None},
        {"diet": None},
        {"allergens": None},
        {"user_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_profile_invalid_values_rejected(client: TestClient, bad_patch: dict) -> None:
    token = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
    ).json()["token"]
    resp = client.patch("/api/profile", headers=_auth_header(token), json=bad_patch)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] in {"VALIDATION_ERROR", "UNKNOWN_ALLERGEN"}


def test_eval_token_creates_fresh_isolated_users_and_exact_response(client: TestClient) -> None:
    payload = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    r1 = client.post("/api/eval/token", json=payload)
    r2 = client.post("/api/eval/token", json=payload)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert list(r1.json().keys()) == ["token"]
    assert list(r2.json().keys()) == ["token"]
    assert r1.json()["token"] != r2.json()["token"]

    p1 = client.get("/api/profile", headers=_auth_header(r1.json()["token"])).json()
    p2 = client.get("/api/profile", headers=_auth_header(r2.json()["token"])).json()
    assert p1["user_id"] != p2["user_id"]
    assert p1["is_eval"] is True and p1["email"] is None
    assert p1["allergens"] == ["peanut"]
    assert Decimal(str(p1["default_budget"])) == Decimal("500.00")


@pytest.mark.parametrize("diet", ALL_DIETS)
def test_eval_token_supports_all_four_diets(client: TestClient, diet: str) -> None:
    token = client.post(
        "/api/eval/token",
        json={"diet": diet.upper(), "allergens": [], "city": "Bengaluru"},
    ).json()["token"]
    profile = client.get("/api/profile", headers=_auth_header(token)).json()
    assert profile["diet"] == diet
    assert profile["default_budget"] is None


def test_eval_token_supports_all_seven_allergens(client: TestClient) -> None:
    resp = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": list(ALL_ALLERGENS), "city": "Delhi", "budget": 1000},
    )
    assert resp.status_code == 200
    profile = client.get("/api/profile", headers=_auth_header(resp.json()["token"])).json()
    assert profile["allergens"] == sorted(ALL_ALLERGENS)


@pytest.mark.parametrize("city", ALL_CITIES)
def test_eval_token_supports_all_six_cities_with_fallback_coords(
    client: TestClient, city: str
) -> None:
    resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": city.lower()},
    )
    assert resp.status_code == 200
    profile = client.get("/api/profile", headers=_auth_header(resp.json()["token"])).json()
    expected = CITY_FALLBACK_COORDINATES[city]
    assert profile["city"] == city
    assert profile["uses_fallback_coordinates"] is True
    assert profile["effective_lat"] == pytest.approx(expected.lat)
    assert profile["effective_lng"] == pytest.approx(expected.lng)


def test_user_isolation_and_shared_authenticate_contract(client: TestClient, isolated_db) -> None:
    tok_a = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["peanut"], "city": "Mumbai", "budget": 300},
    ).json()["token"]
    tok_b = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": ["shellfish"], "city": "Delhi", "budget": 900},
    ).json()["token"]

    client.patch("/api/profile", headers=_auth_header(tok_b), json={"city": "Pune"})
    profile_a = client.get("/api/profile", headers=_auth_header(tok_a)).json()
    profile_b = client.get("/api/profile", headers=_auth_header(tok_b)).json()
    assert profile_a["city"] == "Mumbai"
    assert profile_a["diet"] == "jain"
    assert profile_a["allergens"] == ["peanut"]
    assert profile_b["city"] == "Pune"
    assert profile_b["diet"] == "nonveg"
    assert profile_b["allergens"] == ["shellfish"]

    with isolated_db() as db:
        auth_a = authenticate_access_token(tok_a, db)
        assert str(auth_a.user_id) == profile_a["user_id"]
        assert auth_a.is_eval is True
        assert auth_a.allergens == ("peanut",)
        assert isinstance(auth_a.user, User)
        assert isinstance(auth_a.profile, UserProfile)
        assert (
            db.scalar(
                select(UserAllergen.allergen_code).where(UserAllergen.user_id == auth_a.user_id)
            )
            == "peanut"
        )
        with pytest.raises(AuthenticationError):
            authenticate_access_token("", db)


def test_rate_limiter_returns_429(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    rate_limiter.reset()
    monkeypatch.setattr(settings, "eval_token_rate_limit_per_minute", 2)
    payload = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
    assert client.post("/api/eval/token", json=payload).status_code == 200
    assert client.post("/api/eval/token", json=payload).status_code == 200
    blocked = client.post("/api/eval/token", json=payload)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMITED"
    assert blocked.headers.get("Retry-After")


def test_rate_limiter_evicts_expired_inactive_buckets(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.auth import SlidingWindowRateLimiter

    clock = [100.0]
    monkeypatch.setattr("app.services.auth.time.monotonic", lambda: clock[0])
    limiter = SlidingWindowRateLimiter(window_seconds=10)
    limiter.check("idle-client", 5)
    assert "idle-client" in limiter._events

    clock[0] = 115.0
    limiter.check("active-client", 5)
    assert "idle-client" not in limiter._events
    assert "active-client" in limiter._events


def test_mcp_integration_hook_exact_path_and_lifespan() -> None:
    events: list[str] = []

    async def _stub_mcp_asgi(_scope, _receive, send) -> None:
        resp = JSONResponse({"ok": True, "path": "/mcp"})
        await resp(_scope, _receive, send)

    class _StubMcp:
        app = staticmethod(_stub_mcp_asgi)

        @asynccontextmanager
        async def lifespan(self):
            events.append("enter")
            try:
                yield
            finally:
                events.append("exit")

    app = create_app(mcp_integration=_StubMcp())
    with TestClient(app, follow_redirects=False) as tc:
        assert events == ["enter"]
        mcp_resp = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert mcp_resp.status_code == 200
        assert mcp_resp.json() == {"ok": True, "path": "/mcp"}
        assert tc.get("/health").status_code == 200
        assert tc.get("/missing").status_code == 404
    assert events == ["enter", "exit"]


def test_no_sensitive_values_in_logs_or_errors(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret_pw = "UltraSecretPassword!999"
    with caplog.at_level(logging.INFO):
        signup = client.post(
            "/api/auth/signup",
            json={
                "email": "safe@example.com",
                "password": secret_pw,
                "city": "Bengaluru",
                "diet": "veg",
            },
        )
        raw_token = signup.json()["token"]
        client.get("/api/profile", headers=_auth_header(raw_token))
        client.post("/api/auth/login", json={"email": "safe@example.com", "password": "wrong"})

    combined_logs = caplog.text
    assert secret_pw not in combined_logs
    assert raw_token not in combined_logs
