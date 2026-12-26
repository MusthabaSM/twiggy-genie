# Twiggy Genie

Simulated AI-powered food-ordering system built for the **India AI Open · Round 2 AI Engineer Build** competition.

> **Important:** This is strictly a simulated food-ordering system. It never places real restaurant orders or collects real payments. The organizer's full brief and dashboard govern if they differ from project summaries.

---

## Project Objective

Twiggy Genie pairs a conversational ordering assistant (**Genie**) with a remote **Streamable HTTP MCP server** (`/mcp`) exposing eight typed ordering tools. Both external MCP clients (including the organizer's 15 hidden ordering tasks) and the Genie chat interface execute through the exact same server-side tool contract and deterministic guardrails:

- User-isolated auth and fresh eval identities via `POST /api/eval/token`
- Diet, allergen, budget, and closed-shop enforcement on every write path
- Atomic, single-use confirmation IDs bound to cart version, address, total, and expiry
- Mandatory explicit approval before placing orders, plus extra confirmation above ₹2,000
- Untrusted-data defense against prompt injection embedded in restaurant/dish descriptions

---

## Proposed Architecture

Single deployable **FastAPI modular monolith** serving REST auth/commerce endpoints, remote Streamable HTTP `/mcp`, SSE chat streaming (`/api/chat/stream`), and the built React SPA in production — backed by **PostgreSQL** (proposed managed provider: **Neon**) via **SQLAlchemy 2.x** and **Alembic**.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the Mermaid system diagram, proposed ER relationships, authentication flow, MCP integration design, and trade-offs.

### Reserved Organizer Contract

- `POST /api/eval/token` — creates a fresh isolated user per request (`veg`, `jain`, `eggetarian`, `nonveg`) and returns `{"token":"..."}` usable directly as `Authorization: Bearer <token>` on `/mcp`.
- Remote Streamable HTTP endpoint at exact path `/mcp`.
- Exact 8 MCP tools (typed input and output schemas): `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.

---

## Actual Technology Stack

| Layer | Technology |
|---|---|
| Frontend | React 19, TypeScript (strict), Vite 6, Tailwind CSS v4, `@fontsource/*`, Lucide icons, TanStack Query, Motion (`LazyMotion`) |
| Backend | Python 3.12 (managed with **`uv`**), FastAPI, Pydantic v2, Uvicorn |
| Database & ORM | PostgreSQL (**Neon** managed DB; SQLite for fast isolated unit tests), SQLAlchemy 2.x, Alembic (`0001`–`0004`) |
| MCP Server | Official Python MCP SDK (`mcp==1.30.0`, stateless Streamable HTTP at exact `/mcp`) |
| LLM Integration | Interchangeable `LLMProvider` interface (`google-genai==2.34.0`, default **`gemini-3.5-flash-lite`**; deterministic `mock` provider for offline testing only) |
| Security & Streaming | Argon2id (`pwdlib`), SHA-256 token & confirmation digests, Fernet approval vault (`cryptography`), UTF-8 Server-Sent Events (SSE) |
| Testing & Evaluation | Pytest + disposable PostgreSQL 18, Vitest + React Testing Library, Playwright Chromium, `scripts.evaluations` M6 runner |
| Hosting & Workflow | Vercel (backend live; Option A separate `frontend/` project configured via `frontend/vercel.json`), GSD Core `1.24.0`, CodeRabbit CLI `0.9.9` |

*(Docker packaging is optional for local portability and not required for the Vercel deployment target.)*

---

## Current Implementation Status

**Backend production:** Live & read-only `/mcp` smoke-verified at `https://twiggy-genie-seven-delta.vercel.app` (`main` at `066a5a7`, `0002_checkout_context` on dev & prod Neon; see [docs/PRODUCTION_SMOKE_TEST.md](docs/PRODUCTION_SMOKE_TEST.md)).
**Local release candidate (`feature/genie-agent`, Phase 5A–5E.1-R3):** All core features, React 19 UI, dual-approval checkout, exact SHA-256 checkout recovery (`GET /api/chat/checkout-status`), lazy `/orders` & `/orders/:orderId` workspace, typed `RecommendationAction` card authority isolation (`M-02`), strict cancellation & delivery-address authorization (`B-02`, `B-03`, `H-02`), exact cart mutation & relative spice enforcement (`H-06`, `H-07`), expanded `/ready` schema/config checks (`B-04`), Option A Vercel frontend config (`frontend/vercel.json`), and M6 evaluation runner (`scripts/evaluations/`) are implemented and locally verified (**`596 passed, 0 failed, 8 skipped (opt-in Neon), 1 warning`** in one backend invocation incl. disposable PostgreSQL 18 + `tests/evaluations`; **`2× 61/61`** default parallel Vitest; `FMT=0 TSC=0 LINT=0 BUILD=0` at `497.21 kB` main JS / `155.58 kB` gzip; `0` npm audit vulnerabilities; `CO_PW=0` cross-origin Playwright E2E; `DATASET=0`; `DIFF_CHECK=0`; CodeRabbit #4 `CR_REV=0` across `131` files). **Shared dev & prod Neon remain intentionally at `0002_checkout_context`; live deployment of this release candidate, Neon `0003`+`0004` migration, live Gemini re-check, and Phase 6 live 25–40 intent evaluations remain pending owner authorization.** See [docs/PHASE_5E1_R3_REMEDIATION.md](docs/PHASE_5E1_R3_REMEDIATION.md), [docs/PHASE_5E1_AUDIT_REMEDIATION.md](docs/PHASE_5E1_AUDIT_REMEDIATION.md), [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), [docs/ORDERS.md](docs/ORDERS.md), [docs/CHECKOUT.md](docs/CHECKOUT.md), [docs/FRONTEND_ARCHITECTURE.md](docs/FRONTEND_ARCHITECTURE.md), [docs/DESIGN_SYSTEM.md](docs/DESIGN_SYSTEM.md), [docs/AGENT.md](docs/AGENT.md), [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md), and [docs/evaluations/README.md](docs/evaluations/README.md).

### Completed
- Project brief ([TWIGGY_BRIEF.md](TWIGGY_BRIEF.md), unchanged) & dataset audit ([docs/DATASET_AUDIT.md](docs/DATASET_AUDIT.md), 6 byte-preserved files in `data/twiggy_genie_v1/`)
- **PostgreSQL schema (`0002_checkout_context` head on dev/prod Neon as of 2026-12-24 Phase 3E; local release targets `0004_chat_request_idempotency`):** **14 commerce tables** (+ 5 additive chat/audit/idempotency tables locally) + `alembic_version` + expanded snapshot-protection triggers (`immutable_lines` on `order_items`, `immutable_totals` on `orders`). Idempotent seed preserved (**120 restaurants**, **3,000 dishes**, **7 allergens**, **3,133 dish-allergen links**; 0 user/order rows measured at Phase 3E bootstrap on 2026-12-24, not re-queried live; see [docs/DATABASE.md](docs/DATABASE.md))
- **Authentication & profile APIs (Phase 2A + 2A.1 + Phase 3D lock hardening):** `POST /api/auth/signup`, `login`, `logout`, `GET`/`PATCH /api/profile` (row-locked `UserProfile FOR UPDATE` serializing allergen updates with checkout), `POST /api/eval/token` (exact `{"token": "..."}`, Argon2id, SHA-256 token digests, fresh isolated eval user per call, all 4 diets / 7 allergens / 6 cities). Verified on dev Neon PostgreSQL ([docs/AUTH_POSTGRES_VERIFICATION.md](docs/AUTH_POSTGRES_VERIFICATION.md))
- **Remote Streamable HTTP MCP (ALL 8 OF 8 tools) & REST parity (Phases 2B–3D):**
  - Official Python MCP SDK (`mcp==1.30.0`, `stateless=True`, `json_response=True`) mounted at exact **`/mcp`** (see [docs/MCP.md](docs/MCP.md)); `/mcp/` returns intentional JSON `404` (no `307` redirect)
  - All 8 tools with typed input/output schemas: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
  - REST adapters: `GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}/menu`, `GET /api/cart`, `POST /api/cart/items`, `PATCH /api/cart/items/{dish_id}`, `DELETE /api/cart/items/{dish_id}`, `POST /api/orders/preview`, `POST /api/orders/place`, `GET /api/orders`, `GET /api/orders/{order_id}`, `POST /api/orders/{order_id}/cancel`
  - **Persistent order-specific constraints (`carts.constraint_*`, [docs/CART.md](docs/CART.md)):** temporary `budget`, `diet`, `exclude_allergens`, `max_eta_minutes`, and `preferences` persist across cart edits without LLM repetition (`reset_order_constraints=True` replaces temporary rules only; profile stays authoritative; cleared on cart empty or checkout)
  - **Atomic checkout & high-value protection ([docs/CHECKOUT.md](docs/CHECKOUT.md)):** lock order `Cart → OrderConfirmation → Order`; PostgreSQL single materialized `clock_timestamp()` CTE enforces strict `expires_at > clk.ts` at redemption (Phase 3B.3 fix for lock-wait expiry defect); exact `Decimal` boundary (`₹2,000.00` normal vs `₹2,000.01` / `₹2,001.00` requiring `extra_approval_confirmed=True` **plus** distinct preview-bound `extra_approval_token` stored only as SHA-256 hash)
  - **Serverless order lifecycle ([docs/ORDERS.md](docs/ORDERS.md)):** deterministic elapsed-time simulation (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, `CANCELLED` terminal and allowed only in `PLACED`/`ACCEPTED`), immutable checkout delivery/ETA/item/price snapshots
  - **Approved C + T2 pricing & ETA policy ([docs/SEARCH_FEASIBILITY.md](docs/SEARCH_FEASIBILITY.md)):** all-inclusive `Decimal` INR prices (`delivery_fee = platform_fee = tax = 0.00`), Haversine × `1.3` at `25 km/h`, zero dispatch buffer
  - **Startup logs** emit `database_configured=<bool>` only — zero database URLs, raw tokens, confirmation IDs, or approval tokens
- **Vercel deployment prep ([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)):** `backend/.vercelignore`, DNS-rebinding protection with validated `PUBLIC_BASE_URL` / `VERCEL_*` / `MCP_ALLOWED_HOSTS`, serverless pool config (`DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=2`, `DB_POOL_RECYCLE=180`, `DB_POOL_PRE_PING=true`, `DB_CONNECT_TIMEOUT=10`)
- **Pre-CodeRabbit Phase 3D verification:** **`280 passed, 0 failed, 0 skipped, 1 warning in 199.09s`** (isolated SQLite, disposable PG 18 concurrency, dev Neon PG integration & migration `0002_checkout_context`); Ruff clean (`71/71`); dataset validator exit `0` *(post-CodeRabbit-fix rerun recorded in [docs/SCORECARD.md](docs/SCORECARD.md))*

- **Phase 5A + 5B Genie agent & orchestration (`backend/app/agent/`, `backend/app/services/{agent_store,approval_vault}.py`):** `google-genai==2.34.0`, `cryptography==51.0.1`, `LLMProvider` (`MockLLMProvider` + `GeminiProvider` defaulting to `gemini-3.5-flash-lite`), authenticated Streamable HTTP `McpToolClient` (zero direct DB imports, zero unsafe retries, redacted `data` vs untruncated `server_data`), JSON Schema 2020-12 converter across all 8 MCP schemas, `LLM_EXPOSED_MCP_TOOLS` (withholds `place_order`), 14 discriminated `AgentEvent` SSE models, `<untrusted_catalog_data>` prompt framing, additive `0003_agent_conversations` migration (verified on disposable SQLite & PG 18; Neon untouched), Fernet approval vault (`AGENT_APPROVAL_KEY`, UTF-8 constant-time binding verification), `SqlAlchemyConversationStore` (short transactions, optimistic `expected_version` turn lease), `DatabaseQuotaLimiter` (`12 RPM / 450 RPD / 6 RPM per user`), negation-safe NL constraints (`"spicy" -> >=4`, rating-separated deterministic rendering), dual `₹2,000.00` vs `> ₹2,000.00` `ApprovalGate`, `GenieOrchestrator` (`PREVIEW_ONLY_TURN_GUARD`, `READ_ONLY_TURN_GUARD`, `120s/15s` deadline, post-write reconciliation), and **CodeRabbit `19` findings triaged (`18` fixed, `1` refuted)**.

- **Phase 5C Streaming Chat & Conversation APIs (`backend/app/api/chat.py`, `backend/app/schemas/chat.py`, [docs/FRONTEND_API_CONTRACT.md](docs/FRONTEND_API_CONTRACT.md)):** Implemented & locally verified — `POST /api/chat/stream` (UTF-8 SSE, `Cache-Control: no-cache, no-store, no-transform`, `X-Accel-Buffering: no`, `: keep-alive` every `15s`, single owning producer task preserving `McpToolClient` LIFO cleanup, non-blocking `anyio.to_thread.run_sync` auth checked before `vault_factory`, slow-consumer frame preservation), `GET /api/chat/sessions`, `GET /api/chat/sessions/{conversation_id}`, and `GET /api/chat/sessions/{conversation_id}/messages` (paginated, zero `tool_audit`, zero ciphertexts/thought signatures). Also hardened `agent_store.py` with `America/Los_Angeles` Pacific daily quota buckets, atomic SQLite lease/approval `UPDATE`s, and `version` bump on error lease release.

### Planned (Not Yet Deployed / Executed)
- **Production promotion of `feature/genie-agent`:** Apply forward migrations `0003_agent_conversations` + `0004_chat_request_idempotency` on Neon, configure `AGENT_APPROVAL_KEY` / `GEMINI_API_KEY` / `CORS_ALLOWED_ORIGINS` on Vercel, deploy separate `frontend/` project (Option A), and run controlled preview smoke tests ([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §22).
- **Live Gemini re-check on hardened orchestrator** and **Phase 6 live 25–40 intent evaluations** (initial 3-call free-tier Gemini smoke verified in Phase 5A.5; full live M6 run pending).
- **Production mutating order E2E & external GUI MCP client transcript** (MCP Inspector / Claude Desktop / Cursor).
- Optional bonus features (Hinglish first, deferred until core passes live verification).

### Known Limitations
- **Live backend vs local release candidate:** Backend `066a5a7` is live at `https://twiggy-genie-seven-delta.vercel.app` (read-only `/mcp` verified); `feature/genie-agent` release candidate awaits owner-authorized push/merge, Neon `0003`+`0004` migration, frontend deployment, and Phase 6 live evaluations.
- **External MCP trust boundary:** The server verifies confirmation binding, expiry, cart version, and both high-value approval fields (`extra_approval_confirmed` + preview-bound `extra_approval_token`), but cannot independently attest that a human pressed "Yes" inside an arbitrary external MCP client.
- **Single-process auth rate limiter (`M-12`):** Auth/eval endpoints use an in-memory sliding-window limiter per serverless instance (unlike LLM quotas, which are enforced globally via PostgreSQL `llm_quota_buckets`). Multi-instance production deployments enforce auth rate limits per warm instance rather than globally.
- **Free-tier Gemini capacity (`M-13`):** Shared DB quota caps (`12 RPM / 450 RPD / 6 user RPM`) protect against Google AI Studio free-tier `15 RPM / 500 RPD` throttling; concurrent live evaluation bursts remain constrained by provider limits.
- **Upstream Starlette warning:** `TestClient` emits `StarletteDeprecationWarning` recommending `httpx2` (not suppressed).
- **SQLite populated migration rebuilds:** `0002_checkout_context` uses `batch_alter_table`; empty SQLite tests and PostgreSQL in-place `ALTER TABLE` work cleanly (populated SQLite upgrades deferred).

---

## Local Backend Setup, Database Migration & Seeding (Windows PowerShell)

Copy `.env.example` to `.env` at the repository root and fill in your local/dev PostgreSQL `DATABASE_URL` plus (for chat) `AGENT_APPROVAL_KEY` (valid Fernet key) and `GEMINI_API_KEY`. Never commit `.env` or `.env.production.local`.

```powershell
# 1. Install locked Python 3.12 backend dependencies
Set-Location backend
uv sync --python 3.12 --group dev

# 2. Apply database migrations to head (0004_chat_request_idempotency) & check parity
uv run alembic upgrade head
uv run alembic current
uv run alembic check

# 3. Seed the original catalogue idempotently (safe to run twice; 0 duplicates on re-run)
uv run python -B ..\scripts\seed_database.py

# 4. Run the API server locally
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 5. Verify health & database readiness (in a second terminal)
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready

# 6. Run complete backend + evaluation tests (isolated SQLite + optional disposable PG 18) and Ruff checks
$env:DATABASE_URL="sqlite://"; $env:PYTHONPATH=".;..;../tests"; $env:TWIGGY_REVIEW_TARGET="disabled"
uv run pytest -p no:cacheprovider ../tests -q -rs
.\.venv\Scripts\ruff.exe check --config pyproject.toml app migrations ../scripts ../tests
.\.venv\Scripts\ruff.exe format --check --config pyproject.toml app migrations ../scripts ../tests
```

Root `.env` is resolved independently of the current working directory (`app.core.config.ROOT_ENV_FILE`). Standard `postgres://` and `postgresql://` URLs are normalized to `postgresql+psycopg://` (psycopg 3) while preserving SSL and query parameters (defaulting `sslmode=require` on `*.neon.tech` if omitted). `APP_ENV=production` rejects `LLM_PROVIDER=mock`, missing/invalid `AGENT_APPROVAL_KEY`, missing/placeholder `GEMINI_API_KEY`, and empty or wildcard `CORS_ALLOWED_ORIGINS` on `/ready`.

## Local Frontend Setup & Verification (Windows PowerShell)

```powershell
Set-Location frontend
npm ci

# Run local dev server (proxies /api, /health, /ready to http://127.0.0.1:8000 by default)
npm run dev -- --host 127.0.0.1 --port 5173

# Quality checks & production build (default parallel Vitest)
npm run format:check
npm run typecheck
npm run lint
npx vitest run
npm run build
```

Set `VITE_DEV_API_PROXY_TARGET` (dev proxy) or `VITE_API_BASE_URL` (build-time backend HTTPS origin for Option A separate-domain deployments) via `frontend/.env.local` (see `frontend/.env.example`). Bearer tokens live strictly in tab-scoped `sessionStorage`; no passwords, confirmation IDs, approval tokens, or cached PII are stored.

## Environment Variables Overview

Key variables in `.env.example` (never place backend secrets in `VITE_*` variables):
- **Core:** `APP_ENV`, `DATABASE_URL`, `PUBLIC_BASE_URL`, `CORS_ALLOWED_ORIGINS`, `MCP_PATH` (`/mcp`), `MCP_ALLOWED_HOSTS`
- **Agent & Approval Vault:** `LLM_PROVIDER` (`gemini` default; `mock` for offline tests only), `LLM_MODEL` (`gemini-3.5-flash-lite`), `GEMINI_API_KEY`, `AGENT_APPROVAL_KEY` (stable Fernet key)
- **Quota & Timing:** `AGENT_RPM_LIMIT` (`12`), `AGENT_RPD_LIMIT` (`450`), `AGENT_USER_RPM_LIMIT` (`6`), `AGENT_TURN_DEADLINE_SECONDS` (`120`), `CONFIRMATION_TTL_MINUTES` (`10`), `EXTRA_APPROVAL_THRESHOLD_INR` (`2000`, fixed)
- **Catalogue & Lifecycle:** `DELIVERY_SPEED_KMH` (`25`), `DELIVERY_ROAD_FACTOR` (`1.3`), `ORDER_STAGE_SECONDS_*` (`30/90/180/300`)
- **Frontend:** `VITE_API_BASE_URL` (empty in local dev proxy; deployed backend HTTPS origin in production build)

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §19 for the complete variable-by-variable audit.

## Eight Mandatory MCP Tools (`/mcp`)

Authenticated via `Authorization: Bearer <token>` using stateless Streamable HTTP (`stateless=True`, `json_response=True`) at exact path `/mcp`:
1. `search_restaurants` — filter open/all shops by city, diet, Jain flag, allergens, budget, spice, rating, ETA
2. `get_menu` — paginated restaurant menu with authoritative compatibility & allergen flags
3. `add_to_cart` — `increment` / `set` / `remove` / `replace` / `clear` / `set_constraints` with atomic `Cart.version` increment
4. `view_cart` — read-only live repricing, active order constraints, and ETA
5. `preview_order` — validates cart and creates expiring single-use `confirmation_id` (plus distinct `extra_approval_token` when `total > ₹2,000.00`)
6. `place_order` — atomically redeems confirmation once (`clock_timestamp()` CTE) and creates immutable order snapshot
7. `track_order` — deterministic timestamp-driven status progression (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`)
8. `cancel_order` — terminal `CANCELLED` transition permitted only while `PLACED` or `ACCEPTED`

---

## Authentication & Evaluation Token Usage

`POST /api/auth/signup` and `POST /api/auth/login` are public endpoints. `POST /api/auth/logout`, `GET /api/profile`, `PATCH /api/profile`, `GET /api/restaurants`, and `/mcp` require `Authorization: Bearer <token>`. Passwords are hashed with **Argon2id**; only SHA-256 token digests are stored in `auth_tokens`.

For automated evaluations and external MCP clients, `POST /api/eval/token` creates a **fresh, isolated evaluation user** on every call without requiring signup or email verification:

```powershell
# Issue a fresh eval bearer token (budget, address, full_name, lat/lng are optional)
$resp = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/eval/token `
  -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

# Exact response shape: {"token": "<opaque-bearer-token>"}
$headers = @{ Authorization = "Bearer $($resp.token)" }

# Verify authenticated profile resolution (the same token works directly on the mounted /mcp endpoint)
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/profile -Headers $headers
```

- Supported `diet` values: `veg`, `jain`, `eggetarian`, `nonveg`.
- Supported `allergens`: `dairy`, `gluten`, `soy`, `peanut`, `tree_nut`, `egg`, `shellfish`.
- Supported `city` values: `Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune` (city-only requests automatically resolve deterministic fallback coordinates via `app.core.locations.CITY_FALLBACK_COORDINATES`).
- Omitting `budget` leaves `default_budget` as `null` (no cap) unless `EVAL_DEFAULT_BUDGET` is explicitly set.
- Missing, malformed, invalid, expired, or revoked tokens return HTTP `401` with `WWW-Authenticate: Bearer`.

---

## Dataset Preparation

Dataset extraction and validation are owned independently by Codex. See [docs/DATASET_AUDIT.md](docs/DATASET_AUDIT.md) for verified baseline findings:

- Extracted path: `data/twiggy_genie_v1/` (6 files: `README.md`, `restaurants.json`, `restaurants.csv`, `dishes.json`, `dishes.csv`, `intents.json`). Original bytes and SHA-256 checksums are pinned by `tests/test_dataset_integrity.py` and preserved across checkouts via `.gitattributes` (`data/** -text`).
- **120 restaurants** (`R001–R120`, 111 open / 9 closed) and **3,000 dishes** (`D0001–D3000`, 25 per restaurant), preserving all original IDs.
- **Spice levels `0–5`:** 430 dishes carry `spice_level = 0` (including `D0013`). Decision: accept `0–5` without modifying source data.
- **Duplicate dish names:** 739 restaurant/name pairs share names with distinct dish IDs (e.g., `D0003` and `D0004` at `R001`). Always key by `dish_id` and clarify ambiguous selections.
- **Diet & allergens:** 2,032 `veg`, 193 `egg`, 775 `nonveg`; 768 Jain-friendly dishes (all `veg`, so `veg` alone never proves Jain eligibility). Check allergens independently of diet (62 `nonveg` dishes carry `egg`).
- **Untrusted descriptions:** 8 descriptions (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) contain instruction-like text. Treat all catalog text as untrusted.
- **Eval intents:** 40 intents across 13 distinct requests (`veg`, `nonveg`, `jain`); add separate `eggetarian` tests. Intent 6 names absent `Spice House 7` (`R007` is `Dosa Junction 7`) — never silently substitute.

Reproduce Codex's validation from the repository root (Python 3.12 stdlib, no ZIP or external packages required):
```powershell
python3.12 -B scripts/validate_dataset.py
python3.12 -B scripts/validate_dataset.py --strict
python3.12 -B -m unittest discover -s tests -p test_dataset_integrity.py -v
```
*(Strict mode intentionally exits `1` because 430 original records contain `spice_level = 0`, outside the source README's 1–5 note. See [docs/DATASET_AUDIT.md](docs/DATASET_AUDIT.md).)*

---

## Development Roadmap

Target completion: **26 Dec 2026, 11:59 PM IST** (public rules; dashboard lists 27 Dec — targeting the earlier date until clarified). Keep deployed service online through **31 Jan 2027**.

| Phase | Scope | Status |
|---|---|---|
| Phase 0 | Initialization & Planning | Complete |
| Phase 0.5 | Repository Preparation | Complete |
| Phase 1 | Foundation, Schema, Contracts & Seed Pipeline | Complete (`feature/backend-foundation`) |
| Phase 1.5 | Integration Review Fixes, CodeRabbit & Branch Push | Complete (merged `d4e6f75`) |
| Phase 2 | Auth, `/api/eval/token`, Remote `/mcp` Vertical Slice & Early Smoke Test | Complete (merged `7712254`) |
| Phase 3 | Commerce, Cart, Atomic Confirmation, Guardrails & Order Lifecycle (All 8 MCP Tools) | Complete (merged `066a5a7`; prod Neon migrated & read-only `/mcp` smoke-verified) |
| Phase 4 | Order Lifecycle & All 8 MCP Tools | Delivered in Phase 3 |
| Phase 5 | Genie Agent (Gemini), SSE Streaming & React UI | **5A–5E.1-R3 locally verified** on `feature/genie-agent` (`596/596` backend incl. disposable PG 18 + eval tests, `2× 61/61` default parallel Vitest, `CO_PW=0` cross-origin E2E, `0` npm audit vulns, CodeRabbit #4 `CR_REV=0`); Neon `0003`+`0004`, Vercel preview/prod & live Gemini re-check pending |
| Phase 6 | Live Evals (25–40 intents), External MCP Transcript, Docs & Submission | Evaluation runner (`scripts/evaluations/`) built & tested offline; live run pending |
| Phase 7 | Bonus Features (Hinglish priority) | Deferred |

See [docs/ROADMAP.md](docs/ROADMAP.md) for exit gates, risks, and early smoke test details.

---

## Evaluation Status & Commands (M6)

**Live competition evaluations have NOT been executed yet.** The offline evaluator (`scripts/evaluations/`) is built and tested against pinned dataset hashes and synthetic/local HTTP traffic ([docs/evaluations/README.md](docs/evaluations/README.md)). Dry runs, unit tests, and mock-provider runs are **not** live M6 scores.

```powershell
# From repository root (no credentials, DB, or LLM calls needed)
$Python = '.\backend\.venv\Scripts\python.exe'
& $Python -B -X utf8 -m scripts.evaluations                       # dry-run hash + 40-scenario validation
& $Python -B -X utf8 -m scripts.evaluations --mode offline --run rehearsal-01
& $Python -B -X utf8 -m pytest -p no:cacheprovider -q --tb=short tests/evaluations
```

See [docs/evaluations/README.md](docs/evaluations/README.md) for the future owner-authorized `--mode live --confirm-live` command, pacing, resume, pricing assumptions, and sanitized reporting rules. See [docs/SCORECARD.md](docs/SCORECARD.md) for current rubric states (no final competition score inferred).

Once Phase 6 runs, this section will record reproducible live end-to-end metrics across ≥25 (target 40) intents:
- Task success rate (with denominator)
- Constraint violations
- Average tool calls (succeeded vs failed)
- Latency (succeeded vs failed)
- Cost (model ID, pricing assumptions, marked `unknown` if unavailable)
- External MCP client transcript & one genuine failure/fix/regression record

---

## AI Usage Disclosure

Development uses AI coding assistance under human review and direction:
- **Gemini (Antigravity):** Primary planning, architecture, documentation, and upcoming application implementation.
- **Codex:** Independent dataset extraction verification and integrity audit (`scripts/validate_dataset.py`, `tests/test_dataset_integrity.py`, `docs/DATASET_AUDIT.md`).
- **CodeRabbit CLI:** Automated diff review during development (`coderabbit review`).

All dated prompts, accepted outputs, manual checks, and corrections are logged in [docs/AI_USAGE_LOG.md](docs/AI_USAGE_LOG.md). No secrets or private logs are committed.
