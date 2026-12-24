# Phase 2A.1 — PostgreSQL Authentication Verification

**Date:** 2026-12-24  
**Branch:** `feature/auth-mcp`  
**Target:** Owner-confirmed Neon development PostgreSQL (`0001_commerce` head, psycopg 3)  
**Test File:** [tests/test_auth_postgres.py](../tests/test_auth_postgres.py)

---

## Isolation & Safety Mechanism

- Guarded by explicit opt-in `TWIGGY_REVIEW_TARGET=owner-confirmed-development` (plus assertions verifying `DATABASE_URL` is not overridden in process env, `app_env == "development"`, `postgresql+psycopg`, `db_echo == False`, `*.neon.tech` host, and `alembic_version == "0001_commerce"`).
- Opens a single database connection and outer transaction with `SET LOCAL lock_timeout = '2s'` and `SET LOCAL statement_timeout = '10s'`.
- Binds a `sessionmaker(..., join_transaction_mode="create_savepoint")` session factory via `dependency_overrides[get_db]`, so every application `db.commit()` / `db.rollback()` (including duplicate-email `IntegrityError` recovery) operates strictly on inner **SAVEPOINT**s.
- Passes a no-op `_NoopMcp` stub to `create_app()` so Codex's concurrent MCP edits are never imported or disturbed.
- Unconditionally rolls back the outer transaction in `finally`, then opens a **brand-new read-only session** (`SET TRANSACTION READ ONLY`) confirming:
  - All 8 table counts (`restaurants=120`, `dishes=3000`, `allergens=7`, `dish_allergens=3133`, `users=0`, `user_profiles=0`, `auth_tokens=0`, `user_allergens=0`) match pre-test snapshots identically.
  - Zero tracked synthetic `user_id`s, emails, or `token_hash` digests remain in `users`, `user_profiles`, `auth_tokens`, or `user_allergens`.
- No schema changes, no destructive resets, no production access, and no credentials printed.

---

## Reproduce in PowerShell (from `backend/`)

```powershell
$env:TWIGGY_REVIEW_TARGET = 'owner-confirmed-development'
try {
    uv run --no-sync python -B -m pytest -p no:cacheprovider -v --show-capture=no ../tests/test_auth_postgres.py
} finally {
    Remove-Item Env:TWIGGY_REVIEW_TARGET -ErrorAction SilentlyContinue
}
.\.venv\Scripts\ruff.exe check --config pyproject.toml ../tests/test_auth_postgres.py
.\.venv\Scripts\ruff.exe format --check --config pyproject.toml ../tests/test_auth_postgres.py
```

---

## Actual Observed Results

| Run | Result |
|---|---|
| Initial run (used `.invalid` RFC 2606 email domain) | `1 failed, 2 passed, 1 warning in 22.67s` (`email-validator` rejected `@example.invalid` with HTTP `422`); Ruff flagged 1 `SIM117` and 3 formatting wraps |
| Final run (updated test emails to `@example.com` + Ruff fixes) | **`3 passed, 1 warning in 27.67s`** (exit `0`); post-rollback read-only verification passed with zero persistent rows |
| Ruff lint (`../tests/test_auth_postgres.py`) | **All checks passed** (exit `0`) |
| Ruff format check (`../tests/test_auth_postgres.py`) | **1 file already formatted** (exit `0`) |

*Warning:* Upstream `StarletteDeprecationWarning` recommending `httpx2` instead of `httpx` in `starlette.testclient` (not suppressed).

---

## Verified PostgreSQL Behaviors

- **Registration (`POST /api/auth/signup`):** Normalized email (`strip().lower()`), duplicate case-insensitive email triggers SAVEPOINT rollback → HTTP `409 EMAIL_EXISTS`, password stored with `$argon2id$` prefix (never plaintext), opaque token stored solely as 64-character SHA-256 hex digest (`token_hash != raw_token`), `expires_at` stored as timezone-aware `TIMESTAMPTZ`.
- **Login & Logout (`POST /api/auth/login`, `/logout`):** Valid login issues distinct second token; wrong password and unknown email both return HTTP `401` with `WWW-Authenticate: Bearer` and identical generic message; logout sets timezone-aware `revoked_at` on the active token only (second session stays valid); revoked token returns `401` without echoing token text.
- **Token Expiration:** Moving `expires_at` into the past on PostgreSQL `TIMESTAMPTZ` causes HTTP `401` (`WWW-Authenticate: Bearer`) and raises `AuthenticationError` from `app.core.auth.authenticate_access_token(token, db)`.
- **Profile Retrieval & Updates (`GET/PATCH /api/profile`):** Verified all 4 diets (`veg`, `jain`, `eggetarian`, `nonveg`), all 7 allergen associations (`dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`) including deduplication and replacement on `PATCH`, exact PostgreSQL `NUMERIC(14,2)` Decimal round-trips (`499.95`, `2000.01`, `0.00`), explicit paired coordinates (`lat`/`lng` at 8-decimal precision), clearing optional budget and coordinates back to city fallback.
- **Evaluation Tokens (`POST /api/eval/token`):** Exact `{"token": "..."}` response shape; two identical requests create distinct `user_id`s and tokens (`is_eval=True`, `email=NULL`, `password_hash=NULL`); omitted `budget` persists `NULL`; all 6 supported cities resolve deterministic fallback coordinates; tokens authenticate `GET/PATCH /api/profile` and `authenticate_access_token`.
- **User Isolation:** Updating eval user B (`city`, `diet`, `allergens`) leaves eval user A unchanged; supplying `user_id` in `PATCH /api/profile` fails with HTTP `422`.
- **Post-Test Zero Persistence:** Confirmed in a separate read-only session that `restaurants=120`, `dishes=3000`, `allergens=7`, `dish_allergens=3133`, `users=0`, `user_profiles=0`, `auth_tokens=0`, `user_allergens=0`, and zero tracked synthetic IDs/emails/token hashes remain.

---

## Defects / Observations & Integration Recommendations

- **No Phase 2A implementation defects found** on the exercised PostgreSQL paths.
- **Observation (test/email validation):** `email-validator==2.4.0` (used by Pydantic `EmailStr`) rejects RFC 2606 special-use `.invalid` domains with HTTP `422`. Use `.com` (e.g., `@example.com`) for automated signup fixtures.
- **Integration review recommendations for combined Phase 2:**
  1. Run end-to-end `/api/eval/token` → remote Streamable HTTP `/mcp` checks against PostgreSQL once Codex completes Phase 2B.
  2. Add a multi-session concurrency test on a disposable PostgreSQL database later (e.g., simultaneous duplicate-email signups or simultaneous logout + token read), since single-connection SAVEPOINT rollback verifies SQL behavior rather than row-lock contention.
  3. Keep `Auth and data` rubric at `In progress` until remote `/mcp` auth compatibility and Phase 3 cart/order isolation are verified.
