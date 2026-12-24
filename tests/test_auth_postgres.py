"""Rollback-isolated PostgreSQL verification for Phase 2A authentication & profiles.

Safety:
- Requires explicit TWIGGY_REVIEW_TARGET=owner-confirmed-development opt-in.
- Connects via the shared engine and wraps every write inside a single outer transaction
  with session join_transaction_mode="create_savepoint" so application db.commit() /
  db.rollback() calls operate on SAVEPOINTs only.
- Rolls back the outer transaction unconditionally and verifies in a separate read-only
  session that zero synthetic records remain and all pre-existing/catalogue counts match.
- Uses a no-op MCP stub in create_app() so Codex's concurrent MCP edits are never imported.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthenticationError, authenticate_access_token, hash_access_token
from app.core.config import settings
from app.core.locations import CITY_FALLBACK_COORDINATES
from app.db.session import SessionLocal, engine
from app.main import create_app
from app.models import (
    Allergen,
    AuthToken,
    Dish,
    DishAllergen,
    Restaurant,
    User,
    UserAllergen,
    UserProfile,
)
from app.services.auth import rate_limiter

ALL_ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
ALL_DIETS = ("veg", "jain", "eggetarian", "nonveg")
ALL_CITIES = ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune")


class _NoopMcp:
    """Prevents create_app() from importing app.mcp_server while Codex edits it."""

    @staticmethod
    async def app(_scope: Any, _receive: Any, _send: Any) -> None:
        raise AssertionError("MCP endpoint is intentionally unused in Phase 2A.1 auth checks.")

    @asynccontextmanager
    async def lifespan(self):
        yield


def _snapshot_counts(db: Session) -> dict[str, int]:
    return {
        "restaurants": db.scalar(select(func.count()).select_from(Restaurant)) or 0,
        "dishes": db.scalar(select(func.count()).select_from(Dish)) or 0,
        "allergens": db.scalar(select(func.count()).select_from(Allergen)) or 0,
        "dish_allergens": db.scalar(select(func.count()).select_from(DishAllergen)) or 0,
        "users": db.scalar(select(func.count()).select_from(User)) or 0,
        "user_profiles": db.scalar(select(func.count()).select_from(UserProfile)) or 0,
        "auth_tokens": db.scalar(select(func.count()).select_from(AuthToken)) or 0,
        "user_allergens": db.scalar(select(func.count()).select_from(UserAllergen)) or 0,
    }


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def pg_auth_env(monkeypatch: pytest.MonkeyPatch) -> Generator[dict[str, Any], None, None]:
    """Ensure explicit dev target opt-in and complete outer-transaction rollback isolation."""
    if os.getenv("TWIGGY_REVIEW_TARGET") != "owner-confirmed-development":
        pytest.skip("Requires TWIGGY_REVIEW_TARGET=owner-confirmed-development opt-in")
    if (
        "DATABASE_URL" in os.environ
        or settings.app_env != "development"
        or engine.dialect.name != "postgresql"
        or engine.dialect.driver != "psycopg"
        or settings.db_echo
        or not (engine.url.host or "").endswith(".neon.tech")
    ):
        pytest.fail("Unexpected database target for development PostgreSQL auth verification")

    with SessionLocal() as ro_db:
        ro_db.execute(text("SET TRANSACTION READ ONLY"))
        assert (
            ro_db.scalar(text("SELECT version_num FROM alembic_version")) == "0002_checkout_context"
        )
        before_counts = _snapshot_counts(ro_db)

    assert before_counts["restaurants"] == 120
    assert before_counts["dishes"] == 3000
    assert before_counts["allergens"] == 7
    assert before_counts["dish_allergens"] == 3133

    rate_limiter.reset()
    monkeypatch.setattr(settings, "auth_rate_limit_per_minute", 1000)
    monkeypatch.setattr(settings, "eval_token_rate_limit_per_minute", 1000)

    tracked_user_ids: set[UUID] = set()
    tracked_token_hashes: set[str] = set()
    tracked_emails: set[str] = set()

    conn = engine.connect()
    outer_tx = conn.begin()
    conn.execute(text("SET LOCAL lock_timeout = '2s'"))
    conn.execute(text("SET LOCAL statement_timeout = '10s'"))

    tx_session_factory = sessionmaker(
        bind=conn,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    from app.db.session import get_db

    def _override_get_db() -> Generator[Session, None, None]:
        db = tx_session_factory()
        try:
            yield db
        finally:
            db.close()

    test_app = create_app(mcp_integration=_NoopMcp())
    test_app.dependency_overrides[get_db] = _override_get_db

    try:
        with TestClient(test_app, raise_server_exceptions=False) as client:
            yield {
                "client": client,
                "session_factory": tx_session_factory,
                "tracked_user_ids": tracked_user_ids,
                "tracked_token_hashes": tracked_token_hashes,
                "tracked_emails": tracked_emails,
                "before_counts": before_counts,
            }
    finally:
        test_app.dependency_overrides.clear()
        rate_limiter.reset()
        try:
            if outer_tx.is_active:
                outer_tx.rollback()
        finally:
            conn.close()

    # Post-rollback verification using a brand-new read-only session.
    with SessionLocal() as verify_db:
        verify_db.execute(text("SET TRANSACTION READ ONLY"))
        after_counts = _snapshot_counts(verify_db)
        assert after_counts == before_counts, (
            f"Persistent DB counts drifted: before={before_counts}, after={after_counts}"
        )
        if tracked_user_ids:
            assert verify_db.scalar(select(func.count()).where(User.id.in_(tracked_user_ids))) == 0
            assert (
                verify_db.scalar(
                    select(func.count()).where(UserProfile.user_id.in_(tracked_user_ids))
                )
                == 0
            )
            assert (
                verify_db.scalar(
                    select(func.count()).where(UserAllergen.user_id.in_(tracked_user_ids))
                )
                == 0
            )
        if tracked_emails:
            assert verify_db.scalar(select(func.count()).where(User.email.in_(tracked_emails))) == 0
        if tracked_token_hashes:
            assert (
                verify_db.scalar(
                    select(func.count()).where(AuthToken.token_hash.in_(tracked_token_hashes))
                )
                == 0
            )


def test_postgres_signup_login_logout_hashing_and_expiry(pg_auth_env: dict[str, Any]) -> None:
    client: TestClient = pg_auth_env["client"]
    session_factory = pg_auth_env["session_factory"]
    suffix = uuid4().hex[:12]
    email = f"pg-verify-{suffix}@example.com"
    password = f"PgVerify!{suffix}"
    pg_auth_env["tracked_emails"].add(email)

    # 1. Signup persists Argon2id password hash and SHA-256 token digest (never raw values).
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": f"  {email.upper()}  ",
            "password": password,
            "full_name": "PG Test User",
            "city": "bengaluru",
            "diet": "veg",
            "allergens": ["peanut", "dairy", "peanut"],
            "default_budget": "499.95",
        },
    )
    assert signup.status_code == 201
    token_1 = signup.json()["token"]
    user_id = UUID(signup.json()["profile"]["user_id"])
    pg_auth_env["tracked_user_ids"].add(user_id)
    pg_auth_env["tracked_token_hashes"].add(hash_access_token(token_1))
    assert password not in signup.text

    with session_factory() as db:
        user_row = db.get(User, user_id)
        assert user_row is not None
        assert user_row.email == email
        assert user_row.is_eval is False
        assert user_row.password_hash is not None
        assert user_row.password_hash.startswith("$argon2id$")
        assert password not in user_row.password_hash

        tok_row = db.scalar(
            select(AuthToken).where(AuthToken.token_hash == hash_access_token(token_1))
        )
        assert tok_row is not None
        assert tok_row.token_hash != token_1
        assert len(tok_row.token_hash) == 64
        assert tok_row.expires_at.tzinfo is not None
        assert tok_row.revoked_at is None

        profile_row = db.get(UserProfile, user_id)
        assert profile_row is not None
        assert isinstance(profile_row.default_budget, Decimal)
        assert profile_row.default_budget == Decimal("499.95")
        assert profile_row.lat is None and profile_row.lng is None

    # 2. Duplicate registration (case-insensitive) triggers SAVEPOINT rollback -> 409.
    dup = client.post(
        "/api/auth/signup",
        json={"email": email.upper(), "password": password, "city": "Delhi", "diet": "nonveg"},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_EXISTS"

    # 3. Login success + wrong password + unknown email.
    login_ok = client.post("/api/auth/login", json={"email": email, "password": password})
    assert login_ok.status_code == 200
    token_2 = login_ok.json()["token"]
    assert token_2 != token_1
    pg_auth_env["tracked_token_hashes"].add(hash_access_token(token_2))

    bad_pw = client.post("/api/auth/login", json={"email": email, "password": "wrong"})
    assert bad_pw.status_code == 401
    assert bad_pw.headers.get("WWW-Authenticate") == "Bearer"

    bad_email = client.post(
        "/api/auth/login", json={"email": f"missing-{suffix}@example.com", "password": "wrong"}
    )
    assert bad_email.status_code == 401
    assert bad_email.json()["error"]["message"] == bad_pw.json()["error"]["message"]

    # 4. Logout revokes only token_1; token_2 stays valid; revoked_at is tz-aware in PostgreSQL.
    logout_resp = client.post("/api/auth/logout", headers=_auth_header(token_1))
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"status": "logged_out"}

    with session_factory() as db:
        revoked_row = db.scalar(
            select(AuthToken).where(AuthToken.token_hash == hash_access_token(token_1))
        )
        assert revoked_row is not None
        assert revoked_row.revoked_at is not None
        assert revoked_row.revoked_at.tzinfo is not None

    revoked_use = client.get("/api/profile", headers=_auth_header(token_1))
    assert revoked_use.status_code == 401
    assert revoked_use.headers.get("WWW-Authenticate") == "Bearer"
    assert token_1 not in revoked_use.text

    active_use = client.get("/api/profile", headers=_auth_header(token_2))
    assert active_use.status_code == 200

    # 5. Token expiration enforced on PostgreSQL TIMESTAMPTZ.
    with session_factory() as db:
        tok2_row = db.scalar(
            select(AuthToken).where(AuthToken.token_hash == hash_access_token(token_2))
        )
        assert tok2_row is not None
        tok2_row.expires_at = datetime.now(UTC) - timedelta(seconds=10)
        db.commit()

    expired_use = client.get("/api/profile", headers=_auth_header(token_2))
    assert expired_use.status_code == 401
    assert expired_use.headers.get("WWW-Authenticate") == "Bearer"
    assert token_2 not in expired_use.text

    with session_factory() as db, pytest.raises(AuthenticationError):
        authenticate_access_token(token_2, db)


def test_postgres_profile_diets_allergens_decimal_budget_and_coords(
    pg_auth_env: dict[str, Any],
) -> None:
    client: TestClient = pg_auth_env["client"]
    session_factory = pg_auth_env["session_factory"]

    # Create user with all 7 allergens and exact Decimal budget boundary 2000.01.
    tok_resp = client.post(
        "/api/eval/token",
        json={
            "diet": "eggetarian",
            "allergens": list(ALL_ALLERGENS),
            "city": "Mumbai",
            "budget": "2000.01",
        },
    )
    assert tok_resp.status_code == 200
    assert list(tok_resp.json().keys()) == ["token"]
    token = tok_resp.json()["token"]
    pg_auth_env["tracked_token_hashes"].add(hash_access_token(token))

    get_resp = client.get("/api/profile", headers=_auth_header(token))
    assert get_resp.status_code == 200
    profile = get_resp.json()
    user_id = UUID(profile["user_id"])
    pg_auth_env["tracked_user_ids"].add(user_id)
    assert profile["is_eval"] is True
    assert profile["email"] is None
    assert profile["diet"] == "eggetarian"
    assert profile["allergens"] == sorted(ALL_ALLERGENS)
    assert Decimal(str(profile["default_budget"])) == Decimal("2000.01")
    assert profile["uses_fallback_coordinates"] is True
    assert profile["effective_lat"] == pytest.approx(CITY_FALLBACK_COORDINATES["Mumbai"].lat)
    assert profile["effective_lng"] == pytest.approx(CITY_FALLBACK_COORDINATES["Mumbai"].lng)

    with session_factory() as db:
        user_row = db.get(User, user_id)
        assert user_row is not None and user_row.email is None and user_row.password_hash is None
        prof_row = db.get(UserProfile, user_id)
        assert prof_row is not None
        assert isinstance(prof_row.default_budget, Decimal)
        assert prof_row.default_budget == Decimal("2000.01")
        allergen_rows = set(
            db.scalars(
                select(UserAllergen.allergen_code).where(UserAllergen.user_id == user_id)
            ).all()
        )
        assert allergen_rows == set(ALL_ALLERGENS)

    # Update profile: switch city, diet, replace allergens, explicit coords, budget = 0.00.
    patch_resp = client.patch(
        "/api/profile",
        headers=_auth_header(token),
        json={
            "full_name": "Updated PG Eval",
            "address": "100 Indiranagar",
            "city": "bengaluru",
            "lat": "12.97159876",
            "lng": "77.59456270",
            "diet": "jain",
            "allergens": ["tree_nut", "peanut", "tree_nut"],
            "default_budget": "0.00",
        },
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    assert updated["city"] == "Bengaluru"
    assert updated["diet"] == "jain"
    assert updated["allergens"] == ["peanut", "tree_nut"]
    assert updated["uses_fallback_coordinates"] is False
    assert updated["effective_lat"] == pytest.approx(12.97159876)
    assert Decimal(str(updated["default_budget"])) == Decimal("0.00")

    # Verify PostgreSQL stored exact NUMERIC values and replaced allergens.
    with session_factory() as db:
        prof_row = db.get(UserProfile, user_id)
        assert prof_row is not None
        assert prof_row.default_budget == Decimal("0.00")
        assert prof_row.lat == Decimal("12.97159876")
        assert prof_row.lng == Decimal("77.59456270")
        allergen_rows = set(
            db.scalars(
                select(UserAllergen.allergen_code).where(UserAllergen.user_id == user_id)
            ).all()
        )
        assert allergen_rows == {"peanut", "tree_nut"}

    # Clear optional budget and coordinates back to city fallback.
    clear_resp = client.patch(
        "/api/profile",
        headers=_auth_header(token),
        json={"default_budget": None, "lat": None, "lng": None},
    )
    assert clear_resp.status_code == 200
    assert clear_resp.json()["default_budget"] is None
    assert clear_resp.json()["uses_fallback_coordinates"] is True


def test_postgres_eval_users_isolation_diets_cities_and_optional_budget(
    pg_auth_env: dict[str, Any],
) -> None:
    client: TestClient = pg_auth_env["client"]
    session_factory = pg_auth_env["session_factory"]

    # Two independent eval users with identical payload receive distinct users & tokens.
    payload = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    tok_a = client.post("/api/eval/token", json=payload).json()["token"]
    tok_b = client.post("/api/eval/token", json=payload).json()["token"]
    assert tok_a != tok_b
    pg_auth_env["tracked_token_hashes"].update({hash_access_token(tok_a), hash_access_token(tok_b)})

    prof_a = client.get("/api/profile", headers=_auth_header(tok_a)).json()
    prof_b = client.get("/api/profile", headers=_auth_header(tok_b)).json()
    id_a, id_b = UUID(prof_a["user_id"]), UUID(prof_b["user_id"])
    pg_auth_env["tracked_user_ids"].update({id_a, id_b})
    assert id_a != id_b

    # Modifying User B does not affect User A, and extra user_id override is rejected (422).
    bad_override = client.patch(
        "/api/profile",
        headers=_auth_header(tok_b),
        json={"user_id": str(id_a)},
    )
    assert bad_override.status_code == 422

    client.patch(
        "/api/profile",
        headers=_auth_header(tok_b),
        json={"city": "Pune", "diet": "nonveg", "allergens": ["shellfish"]},
    )
    recheck_a = client.get("/api/profile", headers=_auth_header(tok_a)).json()
    assert recheck_a["city"] == "Bengaluru"
    assert recheck_a["diet"] == "veg"
    assert recheck_a["allergens"] == ["peanut"]

    # Verify shared authenticate_access_token directly on PostgreSQL.
    with session_factory() as db:
        auth_a = authenticate_access_token(tok_a, db)
        assert auth_a.user_id == id_a
        assert auth_a.is_eval is True
        assert auth_a.diet == "veg"
        assert auth_a.allergens == ("peanut",)
        assert auth_a.default_budget == Decimal("500.00")

    # Verify all 4 diets + all 6 cities + omitted optional budget.
    for idx, city in enumerate(ALL_CITIES):
        diet = ALL_DIETS[idx % len(ALL_DIETS)]
        r = client.post("/api/eval/token", json={"diet": diet, "city": city.lower()})
        assert r.status_code == 200
        tok = r.json()["token"]
        pg_auth_env["tracked_token_hashes"].add(hash_access_token(tok))
        prof = client.get("/api/profile", headers=_auth_header(tok)).json()
        pg_auth_env["tracked_user_ids"].add(UUID(prof["user_id"]))
        expected = CITY_FALLBACK_COORDINATES[city]
        assert prof["city"] == city
        assert prof["diet"] == diet
        assert prof["default_budget"] is None
        assert prof["allergens"] == []
        assert prof["uses_fallback_coordinates"] is True
        assert prof["effective_lat"] == pytest.approx(expected.lat)
        assert prof["effective_lng"] == pytest.approx(expected.lng)
