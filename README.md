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

**Phase 1 & 1.5 (Backend Foundation, PostgreSQL Schema, Seeding & Review Fixes) — Complete on `feature/backend-foundation` (not yet merged to `main`).**  
FastAPI foundation, Alembic revision `0001_commerce`, 14 PostgreSQL tables on development Neon, idempotent catalogue seeding, readiness/error-correlation fixes, city fallback coordinates, and CodeRabbit review are complete and verified (`47/47` pytest, Ruff lint & format clean).

### Completed
- Project brief ([TWIGGY_BRIEF.md](TWIGGY_BRIEF.md), unchanged) & dataset audit ([docs/DATASET_AUDIT.md](docs/DATASET_AUDIT.md), 6 byte-preserved files in `data/twiggy_genie_v1/`)
- Backend foundation (`backend/`): `uv` + Python `3.12.10` + `uv.lock`, `app.core.{config,logging,exceptions,locations}`, `app.db.{base,session}`, `app.api.health`, `app.main`
- **PostgreSQL schema (`0001_commerce` head, Codex-owned):** **14 application tables** (`users`, `user_profiles`, `auth_tokens`, `restaurants`, `dishes`, `allergens`, `dish_allergens`, `user_allergens`, `carts`, `cart_items`, `order_confirmations`, `orders`, `order_items`, `order_status_history`) plus `alembic_version` and 2 snapshot-protection triggers (see [docs/DATABASE.md](docs/DATABASE.md))
- **Idempotent seeding:** **120 restaurants** (111 open, 9 closed), **3,000 dishes** (120 menus of 25, 768 Jain-friendly, 430 `spice_level=0`, 0 orphans), **7 allergens**, and **3,133 dish-allergen relationships** (reseed inserts `0` duplicate rows)
- **Endpoints & resilience:** `GET /health` (`200`), `GET /ready` (verifies connectivity, required schema tables, and expected catalogue counts; returns `503` on missing DB, missing schema, or incomplete seed), `X-Request-ID` preserved across `500` errors and exception headers (`Allow`, `WWW-Authenticate`), sanitized JSON logs (including quoted keys/values & query passwords), configurable CORS, and lifespan pool disposal
- **Deterministic city fallback coordinates:** centralized immutable mapping (`app.core.locations.CITY_FALLBACK_COORDINATES`) for all 6 cities (`Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`)
- **Automated verification:** **47/47** pytest passed (with dev opt-in read-only Neon checks; `1` upstream Starlette `httpx2` warning), Ruff lint (`0` errors) and format (`23/23` formatted)

### Planned (Not Yet Implemented)
- Docker packaging (`Dockerfile`, `docker-compose.yml` — **deferred to Phase 2 deployment prep**)
- Auth endpoints, password/token hashing, `POST /api/eval/token`, bearer resolution, and two-user isolation (Phase 2)
- Streamable HTTP `/mcp` server and all 8 typed ordering tools (Phase 2–4)
- Commerce rules, ETA, fees, deterministic guardrails, confirmation binding, and order lifecycle simulator (Phase 3–4)
- Interchangeable `LLMProvider` with initial Gemini integration and Genie agent orchestrator (Phase 5)
- React + TypeScript + Vite + Tailwind web UI with SSE chat, tool trace panel, and live cart panel (Phase 5)
- Live E2E eval harness (25–40 intents) and external MCP client transcript (Phase 6)
- Optional bonus features (Hinglish first, deferred until core passes live verification)

### Known Limitations
- **Docker CLI unavailable locally** — packaging/container build verification deferred to Phase 2.
- **No app auth/MCP/commerce/agent routes yet** — only `/health` and `/ready` are live; schema alone does not enforce tenant isolation or human consent.
- **Upstream Starlette warning:** `TestClient` emits `StarletteDeprecationWarning` recommending `httpx2` (not suppressed; tracked for dependency maintenance).
- **PostgreSQL concurrency & seed retry tests:** Current rollback tests prove sequential DB constraints and rollback isolation, not two-session race conditions or live PostgreSQL seed recovery.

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
| Phase 2 | Auth, `/api/eval/token`, Remote `/mcp` Vertical Slice & Early Smoke Test | Not started |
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
