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

## Technology Stack

| Layer | Planned Technology |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| Backend | Python (managed with **`uv`**), FastAPI, Pydantic v2 |
| Database & ORM | PostgreSQL (**Neon** proposed managed DB), SQLAlchemy 2.x, Alembic |
| MCP Server | Official Python MCP SDK (Streamable HTTP at `/mcp`) |
| LLM Integration | Interchangeable `LLMProvider` interface (**Gemini** initially) |
| Streaming | Server-Sent Events (SSE) |
| Packaging | Docker (`Dockerfile` + `docker-compose.yml` — planned in Phase 1) |
| Quality & Workflow | GSD Core `1.24.0`, CodeRabbit CLI `0.9.9` |

---

## Current Implementation Status

**Phase 2.6B (Final Phase 2 Quality Gate) — Complete locally on `feature/auth-mcp` (not merged to `main`, not publicly deployed yet).**  
Authentication, profile management, PostgreSQL verification, stateless Streamable HTTP `/mcp` (`search_restaurants`), `GET /api/restaurants`, adopted **C + T2** pricing/ETA policy, Vercel deployment readiness, CodeRabbit review (`5/5` findings fixed), and a single complete **`168/168`** test run are complete.

### Completed
- Project brief ([TWIGGY_BRIEF.md](TWIGGY_BRIEF.md), unchanged) & dataset audit ([docs/DATASET_AUDIT.md](docs/DATASET_AUDIT.md), 6 byte-preserved files in `data/twiggy_genie_v1/`)
- **PostgreSQL schema (`0001_commerce` head):** **14 application tables** + `alembic_version` + 2 snapshot-protection triggers; idempotent seed verified (**120 restaurants**, **3,000 dishes**, **7 allergens**, **3,133 dish-allergen links**; see [docs/DATABASE.md](docs/DATABASE.md))
- **Authentication & profile APIs (Phase 2A + 2A.1):** `POST /api/auth/signup`, `login`, `logout`, `GET`/`PATCH /api/profile`, `POST /api/eval/token` (exact `{"token": "..."}`, Argon2id, SHA-256 token digests, fresh isolated eval user per call, all 4 diets / 7 allergens / 6 cities, idle rate-limit bucket eviction, empty `EVAL_DEFAULT_BUDGET=` accepted as `None`). Verified on dev Neon PostgreSQL via rollback-isolated tests ([docs/AUTH_POSTGRES_VERIFICATION.md](docs/AUTH_POSTGRES_VERIFICATION.md))
- **Remote Streamable HTTP MCP (1 of 8 tools) & REST discovery (Phase 2B + 2.5A + 2.6A):**
  - Official Python MCP SDK (`mcp==1.30.0`, `stateless=True`, `json_response=True`) mounted at exact **`/mcp`** (see [docs/MCP.md](docs/MCP.md))
  - Working tool: **`search_restaurants`** (typed input/output schemas, diet/allergen/budget/ETA/spice filters, closed-shop info, untrusted descriptions excluded from projection)
  - **`GET /api/restaurants`** registered in shared `app.main` reusing the exact same search service and bearer auth
  - **`/mcp/`** returns an intentional JSON `404` (no `307` trailing-slash redirect); `/mcp/mcp` returns `404`
  - **Startup logs** emit `database_configured=<bool>` only — zero database URLs (even masked)
- **Approved C + T2 pricing & ETA policy (Phase 2.6A, [docs/SEARCH_FEASIBILITY.md](docs/SEARCH_FEASIBILITY.md)):**
  - Original catalogue prices are **all-inclusive** in exact `Decimal` INR (`delivery_fee = 0.00`, `platform_fee = 0.00`, `tax = 0.00`, no discounts; earlier A + T0 fee/tax proposal superseded)
  - ETA = `prep_minutes + min(20, 2 * (quantity - 1)) + ceil(haversine_km * 1.3 * 60 / 25)` with **no dispatch buffer** (`DELIVERY_SPEED_KMH=25`, `DELIVERY_ROAD_FACTOR=1.3`; earlier 5-min buffer superseded)
  - Inclusive budget cap = tighter of profile and requested caps; literal "under ₹X" uses `strict_under(X)` (`X - 0.01`)
- **Vercel deployment prep ([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)):** `backend/.vercelignore`, DNS-rebinding protection enabled with validated `PUBLIC_BASE_URL` / `VERCEL_PROJECT_PRODUCTION_URL` / `VERCEL_BRANCH_URL` / `VERCEL_URL` / `MCP_ALLOWED_HOSTS` (no wildcards), serverless pool config verified (`DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=2`, `DB_POOL_RECYCLE=180`, `DB_POOL_PRE_PING=true`, `DB_CONNECT_TIMEOUT=10`)
- **Verification (Phase 2.6B):**
  - Single complete `pytest` run (`TWIGGY_REVIEW_TARGET=owner-confirmed-development`): **`168 passed, 1 warning in 78.84s`** (zero skips; includes isolated SQLite, dataset integrity, pricing/ETA/diet/search, official MCP SDK loopback, dev Neon auth, and dev Neon E2E `eval/token → /mcp → search_restaurants → REST parity → zero persistent rows`)
  - CodeRabbit CLI (`--uncommitted --include-untracked --agent`): **completed**, 45 files reviewed, **5/5 findings confirmed & fixed** (empty `EVAL_DEFAULT_BUDGET=`, idle rate-limit bucket eviction, outer rollback cleanup in `test_mcp_postgres.py`, and 2 README clarifications)
  - Ruff lint & format: **clean across all 46 Python files** (after 1-line wrap in `auth.py`)
  - Alembic: `0001_commerce (head)`, `No new upgrade operations detected.` · Dataset validator: exit `0`

### Planned (Not Yet Implemented)
- **Public Vercel deployment & remote external MCP client smoke test** (not deployed yet!)
- **Remaining 7 MCP tools (Phases 3–4):** `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
- Cart editing/confirmation atomicity (every cart-item mutation **must** increment `Cart.version` atomically), ₹2,000/₹2,001 extra approval, lifecycle simulator & cancellation (Phases 3–4)
- Interchangeable `LLMProvider` with initial Gemini integration & Genie orchestrator (Phase 5)
- React + TypeScript + Vite + Tailwind web UI with SSE chat, tool trace panel & live cart panel (Phase 5)
- Live E2E eval harness (25–40 intents) & external MCP Inspector transcript (Phase 6)
- Optional bonus features (Hinglish first, deferred until core passes live verification)

### Known Limitations
- **Not publicly deployed yet** — Vercel project creation, env vars, and public HTTPS smoke test remain pending.
- **Only 1 of 8 MCP tools implemented** (`search_restaurants`); MCP Inspector against public HTTPS has not been run yet.
- **Single-process rate limiter:** In-memory sliding-window limiter resets per instance/cold start on serverless.
- **Upstream Starlette warning:** `TestClient` emits `StarletteDeprecationWarning` recommending `httpx2` (not suppressed).
- **Concurrency tests:** Rollback tests verify sequential SQL constraints and serialized loopback E2E, not multi-session race contention on a disposable PostgreSQL DB.

---

## Local Backend Setup & Verification (Windows PowerShell)

Ensure `.env` exists at the repository root (copied from `.env.example`) with a valid PostgreSQL/Neon `DATABASE_URL`. Never commit `.env`.

```powershell
# 1. Install locked Python 3.12 backend dependencies
Set-Location backend
uv sync --python 3.12

# 2. Run the API server locally
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 3. Verify health & database readiness (in a second terminal)
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready

# 4. Run tests (dataset + config + health + database + integration) and Ruff checks from backend/
uv run pytest -v
.\.venv\Scripts\ruff.exe check --config pyproject.toml app migrations ../scripts ../tests
.\.venv\Scripts\ruff.exe format --check --config pyproject.toml app migrations ../scripts ../tests
```

Root `.env` is resolved independently of the current working directory (`app.core.config.ROOT_ENV_FILE`). Standard `postgres://` and `postgresql://` URLs are normalized to `postgresql+psycopg://` (psycopg 3) while preserving SSL and query parameters (defaulting `sslmode=require` on `*.neon.tech` if omitted).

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
| Phase 1.5 | Integration Review Fixes, CodeRabbit & Branch Push | Complete (`feature/backend-foundation`, pending merge) |
| Phase 2 | Auth, `/api/eval/token`, Remote `/mcp` Vertical Slice & Early Smoke Test | Local quality gate complete (`feature/auth-mcp`); Vercel deploy pending |
| Phase 3 | Commerce, Cart, Atomic Confirmation & Guardrails | Not started |
| Phase 4 | Order Lifecycle Simulator & All 8 MCP Tools | Not started |
| Phase 5 | Genie Agent (Gemini), SSE Streaming & React UI | Not started |
| Phase 6 | Live Evals (25–40 intents), External MCP Transcript, Docs & Submission | Not started |
| Phase 7 | Bonus Features (Hinglish priority) | Deferred |

See [docs/ROADMAP.md](docs/ROADMAP.md) for exit gates, risks, and early smoke test details.

---

## Evaluation Status

**Not yet executed.** No application backend, `/mcp` endpoint, or live model runs exist yet. All rubric categories remain `Unverified` (Bonus: `Deferred`) in [docs/SCORECARD.md](docs/SCORECARD.md).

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
