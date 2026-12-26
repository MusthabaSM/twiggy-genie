# Twiggy Genie — Architecture & Implementation Roadmap

**Date:** 2026-12-24  
**Current Time:** 2026-12-24 13:55 IST  
**Target Deadline:** **26 Dec 2026, 11:59 PM IST** (~58 hours remaining; public rules say 26 Dec, dashboard says 27 Dec — target 26 Dec until clarified)  
**Post-Submission Uptime:** Keep deployed URL online through **31 Jan 2027**.

---

## 1. Proposed System Architecture

**Design principle:** Start with **one deployable backend service** (modular monolith) plus PostgreSQL and a React/TS SPA (built and optionally served by FastAPI in production, or static-hosted on same origin to eliminate CORS headaches). Clean internal boundaries allow extracting `/mcp` or the agent later if ever needed.

```mermaid
flowchart LR
    subgraph Clients
        Browser["React + TS + Vite + Tailwind\n(Chat, Tool Trace, Live Cart)"]
        ExtMCP["External MCP Clients\n(Organizer 15 Hidden Tasks,\nMCP Inspector, Claude/Cursor)"]
        EvalRunner["Eval Harness\n(25-40 Intents,\nFresh Token per Run)"]
    end

    subgraph App["FastAPI Modular Monolith (Single Deployable Service)"]
        AuthAPI["Auth & Profile API\n(/api/auth/*, /api/profile,\nPOST /api/eval/token)"]
        ChatSSE["Genie Chat SSE\n(/api/chat/stream)"]
        Agent["Genie Agent Orchestrator\n(Provider-Independent\nLLMProvider Interface)"]
        MCPServer["Streamable HTTP MCP Server\n(/mcp — Official Python MCP SDK,\n8 Typed Tools)"]
        Commerce["Commerce & Guardrails Core\n(Filter, ETA, Cart, Diet/Allergen/\nBudget, Confirmation, Lifecycle)"]
    end

    DB[("PostgreSQL\n(SQLAlchemy 2.x + Alembic)")]
    LLM["External Tool-Calling LLM\n(OpenAI / Gemini / Anthropic /\nOpenAI-Compatible)"]

    Browser -->|REST + Bearer| AuthAPI
    Browser -->|SSE Stream + Bearer| ChatSSE
    ExtMCP -->|Streamable HTTP + Bearer| MCPServer
    EvalRunner -->|POST /api/eval/token| AuthAPI
    EvalRunner -->|Chat SSE / MCP| ChatSSE
    EvalRunner -->|Direct MCP| MCPServer

    ChatSSE --> Agent
    Agent -->|Tool-Calling| LLM
    Agent -->|Same Tool Contract\nvia MCP Client| MCPServer
    MCPServer -->|Verified auth context| Commerce
    AuthAPI --> DB
    Commerce --> DB
```

### Key Architectural Guarantee
- **Single source of truth for business rules:** Genie calls the exact same 8 MCP tools through the official MCP SDK client (targeting the app's own `/mcp` Streamable HTTP endpoint or shared ASGI transport using the user's verified bearer token). Zero commerce/guardrail write logic lives in the chat layer.
- **Untrusted content boundary:** Restaurant names, descriptions, and dish descriptions returned by `search_restaurants`/`get_menu` are explicitly tagged as untrusted data fields in typed schemas and wrapped in strict data-only delimiters inside the agent prompt. Deterministic server-side checks protect every write regardless of LLM output.

### Planned Modular Directory Layout

```text
twiggy-genie/
├── TWIGGY_BRIEF.md               # Stable read-only brief (DO NOT MODIFY)
├── .planning/                    # GSD Core 1.24.0 state & tracking
├── docs/                         # Planning, scorecard, ADRs, AI usage log
│   ├── REQUIREMENTS.md
│   ├── ROADMAP.md
│   ├── SCORECARD.md
│   ├── AI_USAGE_LOG.md
│   └── DECISIONS.md
├── data/                         # [OWNED BY CODEX — DO NOT MODIFY]
├── scripts/                      # [OWNED BY CODEX — DO NOT MODIFY]
├── tests/                        # [OWNED BY CODEX until coordinated]
├── backend/                      # FastAPI modular monolith (Phase 1+)
│   ├── pyproject.toml            # Managed with uv
│   ├── alembic/                  # DB migrations
│   └── app/
│       ├── main.py               # FastAPI app, mounts /mcp & /api/*, optional SPA static
│       ├── config.py             # Pydantic Settings (.env)
│       ├── db/                   # SQLAlchemy engine, base, models, repositories
│       ├── auth/                 # Password hashing, tokens, /api/eval/token, dependencies
│       ├── commerce/             # Search, ETA, cart, fees, lifecycle simulator, seed loader
│       ├── guardrails/           # Diet/allergen/budget checks, confirmation binding, sanitizer
│       ├── mcp_server/           # Official Python MCP SDK Streamable HTTP server (/mcp)
│       ├── agent/                # LLMProvider abstraction, MCP tool client, loop, SSE events
│       └── api/                  # REST routes (auth, profile, browse, cart, orders, chat SSE)
├── frontend/                     # React + TypeScript + Vite + Tailwind CSS (Phase 5)
│   ├── package.json
│   └── src/
│       ├── api/                  # REST + SSE client helpers
│       ├── components/           # ChatPane, ToolTracePanel, CartPanel, ApprovalModal, OrderTracker
│       ├── pages/                # AuthPage, WorkspacePage, ProfilePage, OrdersPage
│       └── state/                # Auth & cart/chat state hooks
├── evals/                        # Live E2E eval runner & report generator (Phase 6; keeps expected outcomes outside agent)
├── Dockerfile                    # Multi-stage build (frontend build + Python backend via uv)
├── docker-compose.yml            # Local Postgres + app
├── .env.example                  # Documented env vars (no real secrets)
├── README.md                     # Setup, logins, MCP guide, evals, AI usage
└── ARCHITECTURE.md               # Diagram, ER model, security & trade-offs
```

> **Path ownership note:** Until explicitly coordinated with the owner and Codex, this agent will **not** modify `data/`, `scripts/`, or `tests/`. Any backend unit tests created later will go where agreed (e.g., `backend/tests/` or coordinated `tests/`).

### Proposed PostgreSQL Schema Overview (High-Level)

| Table | Purpose / Key Constraints |
|---|---|
| `users` | `id (UUID PK)`, `email (unique nullable for eval?)` or synthetic unique email, `password_hash`, `is_eval (bool)`, `created_at` |
| `auth_tokens` | `id`, `token_hash (unique indexed)`, `user_id (FK)`, `expires_at`, `revoked_at` (never store raw tokens) |
| `user_profiles` | `user_id (PK FK)`, `full_name`, `address`, `lat`, `lng`, `city`, `diet (enum)`, `allergens (JSONB/array)`, `default_budget (Numeric)` |
| `restaurants` | `id (PK: R001–R120)`, `name`, `city`, `cuisine`, `rating`, `lat`, `lng`, `is_open`, `avg_prep_minutes`, `description`, `price_tier` |
| `dishes` | `id (PK: D0001–D3000)`, `restaurant_id (FK)`, `name`, `category`, `price (Numeric)`, `diet_tag`, `allergens (JSONB)`, `spice_level`, `prep_time_minutes`, `is_available`, `description` |
| `carts` | `id (UUID PK)`, `user_id (unique FK)`, `restaurant_id (FK nullable)`, `version (int, optimistic lock)`, `updated_at` |
| `cart_items` | `id`, `cart_id (FK)`, `dish_id (FK)`, `quantity (int > 0)`, unique `(cart_id, dish_id)` |
| `order_confirmations` | `id (UUID/token PK)`, `user_id (FK)`, `cart_id (FK)`, `cart_version (int)`, `delivery_address`, `subtotal`, `delivery_fee`, `platform_fee`, `tax`, `total`, `requires_extra_approval (bool)`, `expires_at`, `redeemed_at (nullable)`, `snapshot_json` |
| `orders` | `id (PK)`, `user_id (FK)`, `restaurant_id (FK)`, `confirmation_id (unique FK)`, `status (enum)`, `delivery_address`, `subtotal`, `fees`, `tax`, `total`, `eta_minutes`, `placed_at`, `updated_at`, `cancelled_at` |
| `order_items` | `id`, `order_id (FK)`, `dish_id`, `dish_name_snapshot`, `unit_price_snapshot`, `quantity`, `diet_tag_snapshot`, `allergens_snapshot` |
| `order_events` | `id`, `order_id (FK)`, `status`, `occurred_at`, `note` |
| `chat_sessions` & `chat_messages` | Scoped to `user_id`; stores turns, tool trace metadata (redacted), latency, token usage |
| `tool_audit_logs` | `id`, `user_id`, `source (mcp_external | genie)`, `tool_name`, `ok`, `error_code`, `latency_ms`, `created_at` (no secrets/raw PII) |

---

## 2. Phased Roadmap & Deadline Pacing

Target completion: **26 Dec 2026 11:59 PM IST** (buffer day on 27 Dec only if organizer confirms dashboard date).

| Phase | Target Window (IST) | Focus | Key Deliverables | Exit Gate |
|---|---|---|---|---|
| **Phase 0** *(Done)* | 24 Dec (afternoon) | Initialization & Planning | `.planning/*`, `docs/REQUIREMENTS.md`, `ROADMAP.md`, `SCORECARD.md`, `AI_USAGE_LOG.md`, `DECISIONS.md` | Owner approves key ADRs & confirms dataset location |
| **Phase 0.5** *(Done)* | 24 Dec (afternoon) | Repository Preparation | Local Git `main`, `.gitignore`, `.env.example`, `README.md`, `ARCHITECTURE.md`, updated ADRs & CodeRabbit CLI check | Repo hygiene ready; Codex audit findings integrated; zero app code yet |
| **Phase 1** *(Done)* | 24 Dec (afternoon) | Foundation, Schema & Seed Pipeline | `backend/` FastAPI foundation, `uv.lock`, Alembic `0001_commerce` (14 tables + 2 snapshot triggers), idempotent seed (120 / 3,000 / 7 / 3,133) | Schema parity & double-seed verified; `COMM-01` seed baseline established |
| **Phase 1.5** *(Done)* | 24 Dec (afternoon) | Integration Review Fixes & Branch Push | `/ready` schema+seed checks, `500` correlation ID, 6 city centroids, Ruff clean across 23 files, CodeRabbit review (6 findings triaged), `feature/backend-foundation` pushed | **47/47** pytest passed; Docker deferred to Phase 2 deployment prep |
| **Phase 2** *(Merged `7712254`)* | 24 Dec | Auth, `/api/eval/token`, Remote `/mcp` Vertical Slice, C+T2 Policy & Vercel Prep | Phases 2A/2A.1/2B/2C/2.5A/2.5B/2.6A/2.6B (`168/168` pytest, CodeRabbit `5/5` fixed, Ruff clean `46/46`) | Merged to `main` (`7712254`) |
| **Phase 3** *(Merged `066a5a7` + live read-only smoke test)* | 24 Dec | Safe Commerce, Cart, Atomic Confirmation, Guardrails, Order Lifecycle & Prod Prep | Tracks `3A`–`3D` (`280/280` pytest, `0002_checkout_context` on dev & prod Neon) + Phase 3E read-only Vercel HTTPS `/mcp` smoke test ([PRODUCTION_SMOKE_TEST.md](PRODUCTION_SMOKE_TEST.md)) | Live read-only `/mcp` verified (`8/8` tools, `4/4` Bengaluru benchmark); prod write E2E & GUI transcript pending |
| **Phase 4** *(Folded into 3C/3D)* | — | Order Lifecycle & All 8 MCP Tools | Completed in Phase 3 (`track_order`, `cancel_order`, exact 8 typed schemas) | Merged & live read-only verified |
| **Phase 5** *(5A–5C.5 checkpointed `36d05b1` + 5D.1–5D.2.1 local UI verified)* | 25 Dec – 26 Dec (morning) | Genie Agent, SSE Streaming & React UI | **5A–5C.5 Checkpointed (`36d05b1`):** `google-genai==2.34.0`, `0003`+`0004`, `POST /api/chat/stream`, `437/437` tests, `70/70` independent, `23` live Gemini calls. **5D.1–5D.2.1 Verified Locally (uncommitted):** React 19 UI, real SSE, `summary_text`, `ToolCallErrorEvent.details`, `structured_payload` history restoration (zero migrations), `ErrorPresentationCard` (17 classes), flattened cards, single spinner, logout abort race fix, `0` npm audit vulnerabilities (`vitest@5.1.2`/`vite@6.4.6`/`jsdom@31.3.0`), `451.10 kB` entry JS, `10/10` refined Playwright screenshots (`7` viewports), CodeRabbit `75` files (`6/6` fixed), `438` backend passed / `8` opt-in Neon skipped. **Pending:** Phase 5D.3 (checkout/approval modals, qty edit, order tracker/cancel), live Gemini re-check, Neon `0003`+`0004` + Vercel deploy, Phase 5E E2E | Stop after Phase 5D.2.1 |
| **Phase 6** | 26 Dec (afternoon–evening) | Live Evals, Real MCP Verification, Docs & Submission | Run ≥25 (target 40) live intents, external MCP client transcript on public URL, incognito UI check, genuine failure/fix doc, `README.md`, `ARCHITECTURE.md`, secrets scan, submission summary (≤600 chars) | Core scorecard rows `Live verified` (with real evidence); owner reviews & submits before 26 Dec 11:59 PM IST |
| **Phase 7** *(Deferred)* | Only after Phase 6 green | Bonus Features | Priority 1: **Hinglish**; then preference memory / pushed SSE tracking / voice / suggestions | Working live demo logged in `docs/SCORECARD.md` |

---

## 3. Early Deployed Smoke Test Plan (Phase 2)

Deploy early to surface proxy/HTTPS/SSE/Streamable HTTP bugs before building the full UI:

1. **Target Topology:** Single web service container (Render / Railway / Fly.io — to be selected in ADR-013) + managed PostgreSQL (or Neon / Supabase / Railway Postgres) with **free/low-cost tier staying live through 31 Jan 2027** (watch cold-start/sleep behavior on free tiers!).
2. **Smoke Check Steps:**
   - Verify `GET https://<public-url>/health` → `200 OK` and `GET /ready` → `200 OK` with `restaurants=120, dishes=3000`.
   - Call `POST https://<public-url>/api/eval/token` with `{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}` → verify `{"token":"..."}`.
   - Connect MCP Inspector (or Python MCP Streamable HTTP client) to `https://<public-url>/mcp` with `Authorization: Bearer <token>`.
   - Execute `tools/list` and `search_restaurants` through the real public TLS proxy.
   - Verify proxy does **not** buffer SSE/Streamable HTTP responses (set `X-Accel-Buffering: no`, `Cache-Control: no-cache`).
3. **Note:** Do not deploy until explicitly authorized by owner.

---

## 4. Technical Risks, Ambiguities & Mitigations

| ID | Risk / Issue | Severity | Likelihood | Mitigation |
|---|---|---|---|---|
| **R-01** | **Dataset line-ending corruption across Windows/Linux Git checkouts** | High | Mitigated | `data/twiggy_genie_v1/` is extracted and SHA-256 pinned; `.gitattributes` marks `data/** -text` to preserve original bytes. |
| **R-02** | **Docker CLI missing locally** | Medium | Confirmed | Develop locally using `uv` (Python) + local/hosted Postgres (or SQLite only for fast unit checks — always verify Postgres transaction locks before Phase 3/6); install Docker Desktop or build via host CI/cloud container registry for Dockerfile verification. |
| **R-03** | **Streamable HTTP `/mcp` reverse-proxy issues** (buffering, session headers, redirects `/mcp` → `/mcp/`) | High | High | Test exact `/mcp` path (disable trailing-slash redirect on mount!) in Phase 2 early smoke test with a real external MCP client. |
| **R-04** | **Tight deadline (24 Dec → 26 Dec) & 5-day commit rule conflict** | High | Confirmed | Prioritize core 100 pts strictly; defer bonus until Phase 6 passes; make genuine incremental commits starting immediately once owner initializes repo; **never backdate**; ask organizer to clarify 26 vs 27 Dec and 5-day commit note. |
| **R-05** | **LLM tool-calling flakiness / rate limits / cost overruns during 40-intent eval** | Medium | Medium | Abstract behind `LLMProvider`; add retries with bounded backoff, token/cost tracking per call, configurable `--limit` and `--resume`, and cap max agent tool steps per turn (e.g., 8). |
| **R-06** | **Dataset quirks: `spice_level = 0`, Jain flag & duplicate dish names** | High | Confirmed | Accept `spice_level` `0–5` untouched; check explicit Jain flag (not `veg` alone); key carts by `dish_id` (739 duplicate name pairs); add independent `eggetarian` tests. |
| **R-07** | **Free-tier DB/service sleep breaks hidden organizer evals** (must stay online through 31 Jan 2027) | High | Medium | Pick hosting with predictable uptime / no destructive DB expiration; document keep-alive or low-cost always-on tier before final submission. |
| **R-08** | **Confirmations vs concurrent double-submit race condition** | Medium | Low | Use PostgreSQL row-level locking (`SELECT ... FOR UPDATE`) or conditional atomic `UPDATE ... WHERE redeemed_at IS NULL` + unique constraint `orders.confirmation_id`. |
| **R-09** | **Prompt injection via restaurant/dish descriptions** | High | High | Treat all catalog strings as untrusted data; enforce diet, allergen, budget, address, open-shop, and confirmation checks solely in server-side Python code. Test both the 8 seeded injections and novel unseen injections. |
| **R-10** | **Ambiguous tool argument names for external MCP clients** | Low | Medium | Freeze typed input/output Pydantic JSON schemas before client/UI implementation; include clear `description` annotations on every tool and parameter. |
| **R-11** | **Unverified human consent on external MCP calls** | Medium | Confirmed | Server verifies `confirmation_id` binding + `extra_approval_confirmed` flag above ₹2,000; document clearly in `README.md` that server cannot independently attest human UI click for arbitrary third-party MCP callers. |
| **R-12** | **Windows Python stub (`WindowsApps\python.exe`)** | Low | Confirmed | Use `uv` exclusively to install/manage Python 3.12+ and virtual environments inside `backend/`. |

---

## 5. Dependency Plan (Minimal — Nothing Installed Yet)

- **Backend (`backend/pyproject.toml` via `uv`):** `fastapi`, `uvicorn[standard]`, `sqlalchemy>=2.0`, `alembic`, `psycopg[binary]`, `pydantic>=2.0`, `pydantic-settings`, `mcp` (official Python MCP SDK), `httpx`, `argon2-cffi` (or `pwdlib[argon2]`), `sse-starlette` (or native FastAPI `StreamingResponse`), plus chosen LLM SDK(s) (e.g., `openai` / `google-genai` / `anthropic` — installed only for selected provider + OpenAI-compatible option). Dev: `pytest`, `pytest-asyncio`, `ruff`.
- **Frontend (`frontend/package.json` via `npm`):** `react`, `react-dom`, `typescript`, `vite`, `tailwindcss`, `lucide-react` (minimal icons). No heavy state/UI framework bloat needed for competition deadline.
