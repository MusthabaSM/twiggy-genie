# Twiggy Genie — Evidence Scorecard

> Copied from [TWIGGY_BRIEF.md](../TWIGGY_BRIEF.md) on **2026-12-24**. Maintain this copy; keep `TWIGGY_BRIEF.md` unchanged.  
> **Weights are available marks, never awarded scores.** All rows start `Unverified` (Bonus: `Deferred`).  
> The organizers run **15 hidden ordering tasks directly against `/mcp`** — a browser demo alone cannot verify those paths.

## Scoring Rubric Status

| Area | Weight | Minimum evidence to collect | State |
|---|---:|---|---|
| Auth and data | 10 | Signup, login, profiles, fresh eval identities, two-user cart and order isolation tests | In progress |
| Commerce | 15 | Seed integrity, filters, ETA fixtures, closed shops, cart totals, lifecycle and cancellation | In progress |
| MCP | 20 | Real remote client transcript, eight typed tools, bearer auth and confirmation tests | In progress |
| Agent | 20 | Actual chat traces for edits, clarification, preview, approval and refusal | Unverified |
| Guardrails | 15 | Direct tool and chat tests for diet, allergens, budgets, extra approval and injected descriptions | Unverified |
| Evals | 10 | Reproducible live end-to-end report with five required metrics and failed cases | Unverified |
| Engineering | 10 | Clean setup, tests, deployed smoke test, docs, AI log, no exposed secrets | In progress |
| Bonus | up to 30 | Working live demonstration of each claimed bonus. Per-feature weights unspecified | Deferred |

**Allowed States:** `Unverified` · `In progress` · `Blocked` · `Locally verified` · `Live verified` (and `Deferred` for Bonus).

---

## Verification Run Log

Distinguish clearly between: **Mocked** · **Real model** · **Local MCP** · **Deployed MCP**. Never infer official marks or invent results.

| Date (IST) | Rubric Area | Run Mode | Command / Reproducible Steps | Observed Result | Evidence Path | Commit | Remaining Gaps |
|---|---|---|---|---|---|---|---|
| 2026-12-24 | Engineering (planning) | Static | Phase 0 planning initialization & tool checks | GSD Core `1.24.0` detected, CodeRabbit `0.9.9` authenticated, `docker` missing | `docs/*`, `.planning/*` | Uncommitted (pre-init) | Repo init & implementation pending |
| 2026-12-24 | Commerce / Engineering (seed fixture only) | Local script + unit tests + clean-clone check | `python3.12 -B scripts/validate_dataset.py`, `--strict`, `unittest discover -s tests -p test_dataset_integrity.py -v` (workspace + temp clean clone) | Default exit `0` (1 warning: 430 `spice_level=0`, 0 errors); strict exit `1` (expected); **13/13** integrity tests OK (`0.336s` workspace, `0.438s` clean clone); 6/6 SHA-256 digests match | `data/twiggy_genie_v1/`, `docs/DATASET_AUDIT.md`, `tests/test_dataset_integrity.py` | `f6977a1` | No DB seed, backend, MCP, model, or live ordering runs yet |
| 2026-12-24 | Engineering (backend foundation) | Local + read-only Neon | `uv sync --python 3.12`, read-only `SELECT 1`, `TestClient` `/health` & `/ready`, `uv run pytest -v`, `uv run ruff check/format` | Neon `SELECT 1` -> `1` (PG `18.7`, pooler client TLS; zero DDL/DML); `/health` `200`, `/ready` `200`; **33/33** pytest passed (`1.87s`, 2 deprecation warnings); Ruff check & format clean (`13/13`) | `backend/app/*`, `tests/test_config.py`, `tests/test_health.py` | Uncommitted (`feature/backend-foundation`) | Codex models/migrations/seed, Dockerfile, deployed smoke test, auth/MCP/agent/evals pending |
| 2026-12-24 | Auth and data / Commerce / Engineering (Phase 1 DB + seed) | Local SQLite + dev Neon (`0001_commerce`) | `alembic upgrade head`, `alembic check`, `scripts/seed_database.py` (twice), Codex integrated review | **14 application tables** + `alembic_version` + 2 snapshot triggers; first seed inserted **120** restaurants, **3,000** dishes, **7** allergens, **3,133** dish-allergen links; second seed inserted **0** duplicates (idempotent); Alembic at `0001_commerce` head, no drift; 42/42 review tests passed (read-only + rollback-only PG guards) | `docs/DATABASE.md`, `docs/PHASE_1_REVIEW.md`, `tests/test_database.py`, `tests/test_phase1_integration.py` | Phase 1.5 commit (`feature/backend-foundation`) | Auth endpoints, MCP, filters, ETA, cart/order APIs, agent, guardrails, evals pending |
| 2026-12-24 | Engineering (Phase 1.5 finalization) | Local + read-only dev Neon + CodeRabbit CLI | Combined `pytest` (`TWIGGY_REVIEW_TARGET=owner-confirmed-development`), `alembic current/check`, `ruff check/format`, `coderabbit review --uncommitted --include-untracked --agent` | **47/47** pytest passed (`50.91s`, 1 upstream Starlette `httpx2` warning); Alembic `0001_commerce (head)` clean; Ruff check & format clean (`23/23`); CodeRabbit reviewed 35 files (**6 findings**: 4 confirmed & fixed, 1 refuted, 1 deferred to Phase 3); `/ready` returns `503` on missing DB/schema/incomplete seed; `500` preserves `X-Request-ID` | `backend/app/db/session.py`, `backend/app/api/health.py`, `backend/app/core/{config,exceptions,locations,logging}.py`, `scripts/validate_dataset.py`, `tests/*` | `d4e6f75` | Docker packaging deferred to Phase 2; no live deployment, auth, MCP, or agent yet |
| 2026-12-24 | Auth and data / Engineering (Phase 2A) | Isolated SQLite (`StaticPool`, Alembic head) + preserved dev Neon checks | `uv add mcp pwdlib[argon2] email-validator`, `uv run pytest -v`, `ruff check/format` | `mcp==1.30.0`, `pwdlib==0.4.2` (Argon2id), `email-validator==2.4.0` installed; signup/login/logout/profile/`POST /api/eval/token`/shared `app.core.auth`/`/mcp` hook implemented; **78/78** pytest passed (`17.97s`, 1 upstream Starlette `httpx2` warning); Ruff check & format clean (`30/30`) | `backend/app/core/auth.py`, `backend/app/services/auth.py`, `backend/app/schemas/auth.py`, `backend/app/api/{auth,profile}.py`, `backend/app/main.py`, `tests/test_auth.py` | Uncommitted (`feature/auth-mcp`) | Codex `/mcp` integration, two-user cart/order isolation (Phase 3), PostgreSQL auth smoke run, Docker & deploy pending; Auth rubric remains `In progress` |
| 2026-12-24 | Auth and data (Phase 2A.1) | Rollback-isolated dev Neon PG (`create_savepoint`) | `TWIGGY_REVIEW_TARGET=owner-confirmed-development pytest ../tests/test_auth_postgres.py` | **3/3** passed (`27.67s`); Argon2id, SHA-256 digests, expiry, revocation, decimals, 4 diets, 7 allergens, 6 city fallbacks, isolation, zero persistent rows verified | `tests/test_auth_postgres.py`, `docs/AUTH_POSTGRES_VERIFICATION.md` | Uncommitted (`feature/auth-mcp`) | Multi-session concurrency test & cart/order isolation pending |
| 2026-12-24 | MCP / Commerce / Engineering (Phase 2B + 2C + 2.5A) | Loopback official MCP SDK + isolated SQLite + rollback-isolated dev Neon PG E2E | `pytest` full suite (`TWIGGY_REVIEW_TARGET=owner-confirmed-development`), targeted `tests/test_mcp_postgres.py`, `ruff check/format`, `alembic current/check`, `validate_dataset.py` | Full run: `146 passed, 1 failed` (`verify_db` hit closed monkeypatched `SessionLocal`); fixed and re-ran `test_mcp_postgres.py`: **`1 passed in 11.42s`** (`eval/token → /mcp initialize → tools/list → search_restaurants → D2110/D2114/D2421/D0607 → REST parity → /mcp/ 404 → zero persistent rows`); Ruff clean (`45/45`); Alembic `0001_commerce (head)`; validator exit `0` | `backend/app/{main.py,api/restaurants.py,mcp_server/server.py}`, `backend/.vercelignore`, `docs/{MCP,DEPLOYMENT}.md`, `tests/{test_config,test_health,test_mcp_integration,test_mcp_postgres}.py` | Uncommitted (`feature/auth-mcp`) | Public Vercel deploy, external Inspector transcript, remaining 7 MCP tools, cart/order/guardrails/agent/evals pending |
| 2026-12-24 | Auth and data / Commerce / MCP / Engineering (Phase 2.6A + 2.6B) | Single complete combined suite (isolated SQLite + dev Neon PG) + CodeRabbit CLI | `TWIGGY_REVIEW_TARGET=owner-confirmed-development pytest -v`, `coderabbit review --uncommitted --include-untracked --agent`, `ruff check/format`, `alembic current/check`, `validate_dataset.py` | **168/168 passed, 1 warning in `78.84s`** (zero skips); C+T2 policy synced (`₹0` fees/tax, `1.3×` road factor, `25 km/h`, no dispatch buffer; six-city replay verified in `SEARCH_FEASIBILITY.md`); CodeRabbit reviewed **45 files, 5/5 findings confirmed & fixed** (incl. empty `EVAL_DEFAULT_BUDGET=`, idle rate-limit eviction, PG outer rollback cleanup); Alembic `0001_commerce (head)`; validator exit `0` | `backend/app/{core/config.py,services/auth.py,services/pricing.py,services/eta.py,mcp_server/server.py}`, `docs/{DECISIONS,DEPLOYMENT,SEARCH_FEASIBILITY,MCP}.md`, `tests/*` | Phase 2.6B commit (`feature/auth-mcp`) | Remaining 7 MCP tools, public Vercel deploy, external MCP Inspector, cart/orders/guardrails/agent/evals pending; no competition score inferred |

---

## Live Evaluation Metrics Summary (Populate in Phase 6 — DO NOT FABRICATE)

| Metric | Value | Denominator / Notes |
|---|---|---|
| Task success rate | *Not run* | Target: ≥25 intents (ideally 40/40) |
| Constraint violations | *Not run* | Diet, allergen, budget, closed-shop, extra-approval, injection |
| Average tool calls | *Not run* | Separate succeeded vs failed calls |
| Latency (p50 / p95 / mean) | *Not run* | Separate succeeded vs failed calls |
| Cost (USD / INR) | *Unknown (not run)* | Include model ID & pricing assumptions; mark unknown if provider omits usage |

---

## Genuine Failures, Fixes & Regression Records (Engineering Log)

### 1. False-Positive `/ready` Probe on Empty Database (Phase 1.5 — Gemini)
- **Failure observed:** Codex's Phase 1 integration review (`docs/PHASE_1_REVIEW.md`) reproduced `GET /ready` returning HTTP `200 {"status": "ready"}` against an empty unmigrated in-memory SQLite database because `check_database_readiness()` ran only `SELECT 1`.
- **Root cause:** Readiness checked network/DB reachability only, without confirming required tables or catalogue seed rows existed.
- **Fix applied:** Updated `check_database_readiness()` (`backend/app/db/session.py`) to verify `SELECT 1`, required table existence (`restaurants`, `dishes`, `allergens`, `dish_allergens`), and exact expected row counts (`120`, `3000`, `7`, `3133`) in one lightweight SQL query; mapped failures in `backend/app/api/health.py` to sanitized HTTP `503` codes (`DATABASE_UNAVAILABLE`, `DATABASE_SCHEMA_MISSING`, `CATALOGUE_NOT_READY`).
- **Regression tests added:** `test_ready_endpoint_returns_503_on_empty_unmigrated_database`, `test_check_database_readiness_detects_empty_partial_and_complete_catalogue`, `test_ready_endpoint_returns_503_on_partial_catalogue` in `tests/test_health.py`.
- **Verification result:** All passed in combined **47/47** pytest run (`50.91s`), including live read-only dev Neon `/ready` → `200`.

### 2. Test Fixture Transaction Rollback Failure (Phase 1 — Codex, from `docs/DATABASE.md`)
- **Failure observed:** Codex's initial SQLite rollback test failed because Alembic inspection left an outer transaction open in the test fixture, so a session commit did not independently persist the pre-existing sentinel row.
- **Root cause:** Uncommitted outer transaction left active by `command.upgrade()`/`command.check()` before entering the test session.
- **Fix applied:** Committed/ended Alembic's outer transaction in the `db` fixture (`tests/test_database.py:38-39`) before yielding sessions.
- **Regression test & result:** `tests/test_database.py::test_rollback` verifies that a conflict after restaurant insertion rolls back new shops while preserving the pre-existing allergen; passed in combined **47/47** pytest run.

### 3. Unhandled HTTP `500` Dropping `X-Request-ID` (Phase 1.5 — Gemini)
- **Failure observed:** Codex's review found unhandled `RuntimeError` responses returned HTTP `500` without `X-Request-ID` in header or body because Starlette's `ServerErrorMiddleware` runs outside `BaseHTTPMiddleware`'s `ContextVar` reset.
- **Fix applied:** Stored `request.state.request_id` immediately in `request_context_middleware` (`backend/app/main.py`) and updated `backend/app/core/exceptions.py` to resolve correlation IDs from `request.state` / `ContextVar` / header / fallback UUID and set `X-Request-ID` on every error response (also preserving `HTTPException.headers` per CodeRabbit review).
- **Regression test & result:** `test_unhandled_exception_is_sanitized_and_preserves_request_id` passed in **47/47** pytest run.

*(Final walkthrough evaluation failure from Phase 5/6 live E2E runs will be added in Phase 6.)*
