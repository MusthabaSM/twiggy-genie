# Twiggy Genie — Architecture

**Status:** Production backend live & read-only `/mcp` smoke-verified at `https://twiggy-genie-seven-delta.vercel.app` (`main` at `066a5a7`, `0002_checkout_context` on dev & prod Neon, ALL 8 MCP tools). **Phase 5A–5C.5 implemented, CodeRabbit-reviewed (`76` files, `CR_EXIT=0`), verified locally, and locally checkpointed** on `feature/genie-agent` (`backend/app/agent/`: `GenieOrchestrator`, `ApprovalGate`, `constraints.py`, `state.py`, `_PreToolStreamGuard`, `LLMProvider`, `gemini-3.5-flash-lite`, `MockLLMProvider`, `McpToolClient`; `backend/app/services/{agent_store,approval_vault}.py` with UTC normalization + Pacific RPD reset & atomic SQLite conditional updates; `backend/app/api/chat.py` & `backend/app/schemas/chat.py` exposing `POST /api/chat/stream` + `GET /api/chat/sessions*` + durable `client_request_id` idempotency; `0003_agent_conversations` + `0004_chat_request_idempotency` verified on disposable SQLite & PG 18; **`437/437` repo tests, `70/70` independent regressions, `23` total live Gemini free-tier calls** — zero live calls in 5B.6/5C.5; [docs/AGENT_GUARDRAIL_REMEDIATION.md](docs/AGENT_GUARDRAIL_REMEDIATION.md), [docs/FRONTEND_API_CONTRACT.md](docs/FRONTEND_API_CONTRACT.md), [docs/AGENT.md](docs/AGENT.md)). Shared dev & prod Neon remain intentionally at `0002_checkout_context`. Live Gemini re-check, React UI (`5D`), Vercel `AGENT_APPROVAL_KEY` + `0003`/`0004` deploy, and full live evaluations remain pending.
**Source of Truth:** [TWIGGY_BRIEF.md](TWIGGY_BRIEF.md), [docs/AGENT.md](docs/AGENT.md), [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md), [docs/PRODUCTION_SMOKE_TEST.md](docs/PRODUCTION_SMOKE_TEST.md), [docs/DATABASE.md](docs/DATABASE.md), [docs/CART.md](docs/CART.md), [docs/CHECKOUT.md](docs/CHECKOUT.md), [docs/ORDERS.md](docs/ORDERS.md), [docs/MCP.md](docs/MCP.md), [docs/SEARCH_FEASIBILITY.md](docs/SEARCH_FEASIBILITY.md), [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md), [docs/DECISIONS.md](docs/DECISIONS.md)

---

## 1. High-Level System Architecture

Twiggy Genie is designed initially as a **single deployable modular monolith** in Python (FastAPI, managed with `uv`) backed by **PostgreSQL** (proposed managed provider: **Neon**) via **SQLAlchemy 2.x** and **Alembic**. Both external MCP clients and the Genie conversational UI execute strictly through the same `/mcp` tool contract and server-side guardrails.

```mermaid
flowchart LR
    subgraph Clients
        WebUI["React + TS + Vite + Tailwind\n(Chat, Tool Trace, Live Cart)"]
        ExtMCP["External MCP Clients\n(Organizer 15 Hidden Tasks,\nMCP Inspector, Claude / Cursor)"]
        Eval["Eval Runner\n(25-40 Intents,\nFresh Token per Scenario)"]
    end

    subgraph Monolith["FastAPI Modular Monolith (Single Service)"]
        Auth["Auth & Profile API\n(/api/auth/*, /api/profile,\nPOST /api/eval/token)"]
        SSE["Chat SSE Endpoint\n(/api/chat/stream)"]
        Agent["Genie Agent Orchestrator\n(Interchangeable LLMProvider\n— Gemini initial)"]
        MCP["Streamable HTTP MCP Server\n(/mcp — Official Python MCP SDK,\n8 Typed Tools)"]
        Core["Commerce & Guardrails Core\n(Filter, ETA, Fees, Diet/Allergen/\nBudget, Confirmation, Lifecycle)"]
    end

    DB[("PostgreSQL / Neon\n(SQLAlchemy 2.x + Alembic)")]
    LLM["LLM Provider API\n(Gemini initially;\nOpenAI / Anthropic swappable)"]

    WebUI -->|REST + Bearer| Auth
    WebUI -->|SSE + Bearer| SSE
    ExtMCP -->|Streamable HTTP + Bearer| MCP
    Eval -->|POST /api/eval/token| Auth
    Eval -->|Direct MCP| MCP
    Eval -->|Chat SSE| SSE

    SSE --> Agent
    Agent -->|Tool-Calling API| LLM
    Agent -->|Official MCP Client\n(same 8 tools)| MCP
    MCP -->|Verified user context| Core
    Auth --> DB
    Core --> DB
```

---

## 2. Database Relationships (`0002_checkout_context` on Neon + Additive `0003_agent_conversations` in Repo, 18 Tables Total)

Original dataset identifiers (`R001–R120`, `D0001–D3000`) and raw dish spice levels (`0–5`) are preserved verbatim without mutating source data. Commerce tables deployed on Neon (`0002_checkout_context`, 14 tables): `users`, `user_profiles`, `auth_tokens`, `restaurants`, `dishes`, `allergens`, `dish_allergens`, `user_allergens`, `carts` (with persistent `constraint_*` columns), `cart_items`, `order_confirmations` (with `items_snapshot`, `constraints_snapshot`, delivery/ETA snapshots, and `extra_approval_token_hash`), `orders` (with immutable delivery/ETA/instruction/preference snapshots), `order_items`, and `order_status_history` (plus `alembic_version` and expanded snapshot-immutability triggers; see [docs/DATABASE.md](docs/DATABASE.md)).

**Additive Phase 5B tables (`0003_agent_conversations`, verified on disposable SQLite & PostgreSQL 18; NOT yet applied to shared dev or prod Neon):**
- `chat_sessions` — user-scoped conversation state (9 states), optimistic `version`, `active_turn_id`/`turn_lease_expires_at`, `constraints_json`, `display_context_json`, `pending_clarification_json`, Fernet-encrypted `pending_confirmation_id_enc` & `pending_extra_approval_token_enc` + binding columns, `active_order_id`, `last_cart_version`, `expires_at`
- `chat_messages` — bounded, redacted sequential message history (`user` / `assistant` / `system_notice`, unique `(session_id, seq)`)
- `tool_audit_logs` — sanitized MCP tool & LLM-step audit entries (latency, error codes, token usage, `model_id`)
- `llm_quota_buckets` — multi-instance shared atomic RPM/RPD counters (`12 RPM` global, `450 RPD` global, `6 RPM` per user)

Key Phase 1 hardening details:
- **`GET /ready`** verifies DB connectivity (`SELECT 1`), required table existence (`restaurants`, `dishes`, `allergens`, `dish_allergens`), and exact expected seed counts (`120`, `3000`, `7`, `3133`) in one lightweight query — returning sanitized HTTP `503` when DB, schema, or catalogue data is missing.
- **Deterministic city fallback coordinates:** `app.core.locations.CITY_FALLBACK_COORDINATES` (immutable `MappingProxyType`) defines dataset-derived centroids for all 6 supported cities (`Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`); unknown cities raise `ValueError`.
- **Error correlation & sanitization:** `X-Request-ID` is persisted on `request.state` so outer `ServerErrorMiddleware` HTTP `500` responses include the correlation ID in both header and JSON body without leaking internals; `HTTPException` headers (`Allow`, `WWW-Authenticate`) are preserved; logging redacts quoted keys/values and sensitive DB URL query params.

```mermaid
erDiagram
    USERS ||--|| USER_PROFILES : has
    USERS ||--o{ AUTH_TOKENS : owns
    USERS ||--o| CARTS : owns
    USERS ||--o{ ORDER_CONFIRMATIONS : requests
    USERS ||--o{ ORDERS : places
    USERS ||--o{ CHAT_SESSIONS : starts
    USERS ||--o{ TOOL_AUDIT_LOGS : generates

    RESTAURANTS ||--o{ DISHES : serves
    RESTAURANTS ||--o{ CARTS : selected_in
    RESTAURANTS ||--o{ ORDERS : fulfills

    CARTS ||--o{ CART_ITEMS : contains
    DISHES ||--o{ CART_ITEMS : referenced_by

    ORDER_CONFIRMATIONS ||--o| ORDERS : redeemed_into
    ORDERS ||--o{ ORDER_ITEMS : contains
    ORDERS ||--o{ ORDER_EVENTS : tracks

    CHAT_SESSIONS ||--o{ CHAT_MESSAGES : records

    USERS {
        uuid id PK
        string email UK
        string password_hash
        boolean is_eval
        timestamptz created_at
    }
    USER_PROFILES {
        uuid user_id PK_FK
        string full_name
        text address
        float lat
        float lng
        string city
        enum diet "veg|jain|eggetarian|nonveg"
        jsonb allergens
        numeric default_budget
    }
    AUTH_TOKENS {
        uuid id PK
        string token_hash UK
        uuid user_id FK
        timestamptz expires_at
        timestamptz revoked_at
    }
    RESTAURANTS {
        string id PK "R001-R120"
        string name
        string city
        string cuisine
        numeric rating
        float lat
        float lng
        boolean is_open
        int avg_prep_minutes
        text description "untrusted"
    }
    DISHES {
        string id PK "D0001-D3000"
        string restaurant_id FK
        string name "may repeat; key by id"
        string category
        numeric price
        enum diet_tag "veg|egg|nonveg"
        boolean is_jain_friendly
        jsonb allergens
        int spice_level "0-5 preserved"
        int prep_time_minutes
        boolean is_available
        text description "untrusted"
    }
    CARTS {
        uuid id PK
        uuid user_id UK_FK
        string restaurant_id FK
        int version "optimistic lock"
        timestamptz updated_at
    }
    CART_ITEMS {
        uuid id PK
        uuid cart_id FK
        string dish_id FK
        int quantity
    }
    ORDER_CONFIRMATIONS {
        uuid id PK
        uuid user_id FK
        uuid cart_id FK
        int cart_version
        text delivery_address
        numeric subtotal
        numeric delivery_fee "0.00 under C+T2"
        numeric platform_fee "0.00 under C+T2"
        numeric tax "0.00 under C+T2"
        numeric total
        boolean requires_extra_approval "total > 2000"
        timestamptz expires_at
        timestamptz redeemed_at
        jsonb snapshot_json
    }
    ORDERS {
        uuid id PK
        uuid user_id FK
        string restaurant_id FK
        uuid confirmation_id UK_FK
        enum status "PLACED..DELIVERED|CANCELLED"
        text delivery_address
        numeric total
        int eta_minutes
        timestamptz placed_at
        timestamptz cancelled_at
    }
    ORDER_ITEMS {
        uuid id PK
        uuid order_id FK
        string dish_id
        string dish_name_snapshot
        numeric unit_price_snapshot
        int quantity
    }
    ORDER_EVENTS {
        uuid id PK
        uuid order_id FK
        enum status
        timestamptz occurred_at
        string note
    }
```

> **Note:** Exact column names for `RESTAURANTS` and `DISHES` will be finalized directly against the dataset JSON/CSV schema during Phase 1 without modifying Codex's source files or dropping fields such as `spice_level = 0` or duplicate dish names with unique IDs.

---

## 3. Authentication & Tenant Isolation Flow

All tokens — whether issued by user signup/login or by `POST /api/eval/token` — use the same opaque bearer token pipeline. Raw tokens are **never** stored in the database or logs; only SHA-256 hashes are persisted in `auth_tokens`.

```mermaid
sequenceDiagram
    participant Client as Browser / External MCP / Eval Runner
    participant API as FastAPI Auth (/api/*)
    participant MCP as Streamable HTTP (/mcp)
    participant DB as PostgreSQL (Neon)

    alt Eval Identity
        Client->>API: POST /api/eval/token {diet, allergens, city, budget}
        API->>DB: Insert fresh user (is_eval=true) + user_profile + hashed token
        API-->>Client: 200 {"token": "<opaque-bearer>"}
    else Standard User
        Client->>API: POST /api/auth/signup or /login
        API->>DB: Verify Argon2 password hash + store hashed token
        API-->>Client: 200 {"token": "<opaque-bearer>", "user": ...}
    end

    Client->>MCP: Streamable HTTP request + Authorization: Bearer <token>
    MCP->>DB: Hash token, verify active & unexpired, load user + profile
    alt Missing / invalid / expired / revoked
        MCP-->>Client: 401 Unauthorized
    else Valid user context
        MCP->>DB: Scope all cart, confirmation, and order queries to user_id
        MCP-->>Client: Typed MCP JSON-RPC response
    end
```

---

## 4. MCP Integration & Guardrail Boundary

- **Transport:** Official Python MCP SDK (`mcp==1.30.0`) serving **stateless Streamable HTTP** (`stateless=True, json_response=True`) at exact path `/mcp` via `_ExactPathASGIRoute`. Trailing-slash `/mcp/` returns an intentional JSON `404` (no `307` redirect); `/mcp/mcp` returns `404`.
- **Host/origin protection (Vercel-ready):** DNS-rebinding protection remains enabled (`enable_dns_rebinding_protection=True`). Only loopback hosts, non-wildcard `CORS_ALLOWED_ORIGINS`, `PUBLIC_BASE_URL`, strictly validated Vercel system hostnames (`VERCEL_PROJECT_PRODUCTION_URL`, `VERCEL_BRANCH_URL`, `VERCEL_URL`), and optional `MCP_ALLOWED_HOSTS` are trusted (never incoming request headers or wildcards).
- **Adopted C + T2 pricing & ETA:** Catalogue prices are all-inclusive (`Decimal` INR, `delivery_fee = platform_fee = tax = 0.00`); ETA = `prep_minutes + min(20, 2 * (quantity - 1)) + ceil(haversine_km * 1.3 * 60 / 25)` with no dispatch buffer (`DELIVERY_ROAD_FACTOR=1.3`, `DELIVERY_SPEED_KMH=25`). Earlier A + T0 fee/tax and 5-min dispatch assumptions are superseded (see [docs/DECISIONS.md](docs/DECISIONS.md) and [docs/SEARCH_FEASIBILITY.md](docs/SEARCH_FEASIBILITY.md)).
- **Shared REST parity:** `GET /api/restaurants` (registered in `app.main`) delegates to the exact same `search_restaurants` service and `get_current_user` bearer auth as `/mcp`.
- **Startup logging hygiene:** Application startup logs emit `database_configured=<bool>` only — zero database URLs (even sanitized).
- **Tools (ALL 8 of 8 implemented & verified locally across SQLite, disposable PG 18 & dev Neon):**
  1. `search_restaurants` *(implemented & verified)*
  2. `get_menu` *(implemented & verified)*
  3. `add_to_cart` *(implemented & verified — persistent `carts.constraint_*`, atomic `Cart.version` bump)*
  4. `view_cart` *(implemented & verified — read-only live repricing + persisted order constraints)*
  5. `preview_order` *(implemented & verified — CSPRNG `confirmation_id`, snapshots, distinct `extra_approval_token` above ₹2,000)*
  6. `place_order` *(implemented & verified — `Cart → OrderConfirmation → Order` locks, materialized `clock_timestamp()` CTE redemption)*
  7. `track_order` *(implemented & verified — serverless timestamp simulator, stored checkout ETA/delivery snapshots, `populate_existing=True`)*
  8. `cancel_order` *(implemented & verified — `PLACED`/`ACCEPTED` only, terminal `CANCELLED`, post-lock `clock_timestamp()`)*
- **Single write path:** Genie invokes these exact same tools through the MCP client using the authenticated user's bearer token. It never imports commerce write models directly.
- **Deterministic server-side enforcement:**
  - `add_to_cart`: checks open shop, diet (`veg`, `jain` using explicit Jain flag, `eggetarian`, `nonveg`), independent allergen intersection, and projected budget (`total <= budget`). Increments `carts.version`.
  - `preview_order`: rechecks all constraints, computes totals server-side, sets `requires_extra_approval = (total > 2000)`, persists confirmation snapshot with TTL.
  - `place_order`: atomically validates and redeems confirmation **once** (`SELECT ... FOR UPDATE` / conditional `UPDATE ... WHERE redeemed_at IS NULL` + unique FK on `orders.confirmation_id`), verifies `cart_version`, `delivery_address`, `total`, expiry, `user_id`, and `extra_approval_confirmed` when `total > 2000`.
  - `cancel_order`: allowed only before cutoff (`PLACED` / `ACCEPTED`); `CANCELLED` is strictly terminal.
- **Untrusted catalog text:** Restaurant and dish descriptions are marked untrusted in tool responses and wrapped in data-only delimiters inside Genie's system prompt. Deterministic server code prevents injected instructions from changing addresses, granting consent, overriding diet/budget rules, or faking availability.
- **Approval verification limit:** The server verifies confirmation integrity and the `extra_approval_confirmed` flag above ₹2,000, but cannot independently prove human click intent for an arbitrary external MCP client calling both tools directly. Inside Genie's web UI, placement and extra approval require explicit user action.

---

## 5. Key Architectural Trade-offs

| Decision | Benefit | Trade-off / Mitigation |
|---|---|---|
| **Modular monolith** instead of microservices | Fast to build, single deployment, shared DB transaction boundary for atomic confirmation redemption, zero internal network hops. | LLM latency shares the same runtime pool — mitigated with async I/O and bounded timeouts. |
| **PostgreSQL (Neon) + SQLAlchemy 2.x + Alembic** | Real row-level locking (`FOR UPDATE`), reproducible migrations, reliable serverless hosting option. | Check Neon cold-start / compute-pause and free-tier quotas before keeping live through 31 Jan 2027. |
| **Interchangeable `LLMProvider` (Gemini initial)** | Easy to swap or benchmark models without rewriting agent orchestration or tool loops. | Slightly more initial adapter scaffolding; prevents vendor lock-in and standardizes token/cost logging. |
| **Opaque hashed bearer tokens** vs stateless JWT | Instant logout/revocation, zero raw tokens in DB, simple rotation. | One indexed DB lookup per request (negligible at competition scale). |
| **Lazy time-based order simulator** | Deterministic, survives restarts, requires no background worker daemon. | Status advances on read (`track_order` / UI poll); live SSE push is deferred to Phase 7 bonus. |
| **Same `/mcp` tool path for Genie** | Guarantees parity with organizer's 15 hidden MCP tasks and zero shadow business rules. | Slight protocol overhead per tool call vs direct function call — worthwhile for contract fidelity and clean tracing. |
| **Preserve `spice_level = 0` & duplicate dish names** | Faithful to source dataset, avoids silent data corruption. | UI/agent must key by `dish_id`, display `spice_level = 0` transparently (undocumented meaning), and clarify ambiguous dish-name requests. |
