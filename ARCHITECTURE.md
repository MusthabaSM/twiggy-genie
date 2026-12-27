# Twiggy Genie — Architecture

**Status:** **LIVE IN PRODUCTION** (`main` @ `213da71`, docs @ `main`, Neon PostgreSQL **`0005_group_ordering`**):
- Frontend (`twiggy-genie-web`): `https://twiggy-genie-web-snowy.vercel.app` (React 19 + TS strict + Vite 6 + Tailwind v4)
- Backend API (`twiggy-genie`): `https://twiggy-genie-seven-delta.vercel.app` (`bom1`, `/health` `200`, `/ready` `200`)
- Remote Streamable HTTP MCP: `https://twiggy-genie-seven-delta.vercel.app/mcp` (`8/8` typed tools; `/mcp/` returns JSON `404`)
- Phase 6B live evaluation (`a026d47`): **`34/40 (85.0%)`, `0/40` constraint violations, `1.675` avg tool calls, `35.9s` mean / `34.6s` p50 / `52.7s` p95 E2E latency, `$0.1613` / `₹14.97` paid-tier equivalent (`$0.00` billed on free tier)**.
- Separate Phase 7F verification (`213da71`, `phase7f-verify-6`, `IDs 5, 15, 19, 20, 29, 34`): `0` failed, `0` violations, `1.33` avg tool calls.
- Bonus features live: Web Speech voice dictation & read-aloud (`en-IN`, `hi-IN`, `ta-IN`), Hinglish/Tanglish discovery & IST meal-period suggestions (`POST /api/discovery`), and authenticated 2-user shared group ordering (`/groups`, `/api/groups/*`, schema `0005_group_ordering`).

**Source of Truth:** [TWIGGY_BRIEF.md](TWIGGY_BRIEF.md), [docs/PHASE_7D_INTEGRATION.md](docs/PHASE_7D_INTEGRATION.md), [docs/BONUS_EXPERIENCE.md](docs/BONUS_EXPERIENCE.md), [docs/GROUP_ORDERING.md](docs/GROUP_ORDERING.md), [docs/DATABASE.md](docs/DATABASE.md), [docs/CART.md](docs/CART.md), [docs/CHECKOUT.md](docs/CHECKOUT.md), [docs/ORDERS.md](docs/ORDERS.md), [docs/MCP.md](docs/MCP.md), [docs/AGENT.md](docs/AGENT.md), [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md), [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), [docs/DECISIONS.md](docs/DECISIONS.md)

---

## 1. High-Level System Architecture

Twiggy Genie deploys as **two separate Vercel projects** backed by one **Neon PostgreSQL 18** database:
1. **`twiggy-genie-web`** (React 19 + TypeScript + Vite 6 + Tailwind CSS v4) — static SPA consuming the backend via strict single-origin CORS (`VITE_API_BASE_URL=https://twiggy-genie-seven-delta.vercel.app`).
2. **`twiggy-genie`** (Python 3.12 FastAPI modular monolith managed with `uv`, region `bom1`) — hosts REST auth/commerce/discovery/group endpoints, SSE chat streaming (`/api/chat/stream`), and the remote stateless Streamable HTTP MCP server at exact path `/mcp`.

Both external MCP clients (including the organizer's 15 hidden tasks) and Genie execute strictly through the exact same `/mcp` tool contract and deterministic server-side guardrails.

```mermaid
flowchart LR
    subgraph Clients["Clients"]
        WebUI["React 19 Web App<br/>twiggy-genie-web<br/>Chat, Voice, Cart, Orders, Groups"]
        ExtMCP["External MCP Clients<br/>Organizer Tasks, Inspector,<br/>Claude / Cursor"]
        Eval["Eval Runner<br/>40 Intents, Fresh Token<br/>per Scenario"]
    end

    subgraph Backend["FastAPI Modular Monolith (twiggy-genie)"]
        Auth["Auth & Profile API<br/>/api/auth/*, /api/profile,<br/>POST /api/eval/token"]
        SSE["Chat SSE Endpoint<br/>POST /api/chat/stream"]
        Agent["Genie Orchestrator<br/>Interchangeable LLMProvider<br/>Gemini 3.5 Flash-Lite"]
        Bonus["Bonus REST APIs<br/>POST /api/discovery<br/>/api/groups/*"]
        MCP["Streamable HTTP MCP<br/>/mcp - Official Python SDK<br/>8 Typed Tools"]
        Core["Commerce & Guardrails Core<br/>Filter, ETA, Pricing, Diet,<br/>Allergens, Budget, Lifecycle"]
    end

    DB[("Neon PostgreSQL 18<br/>SQLAlchemy 2.x + Alembic<br/>0005_group_ordering")]
    LLM["Gemini API<br/>Swappable Provider Interface"]

    WebUI -->|"REST + Bearer"| Auth
    WebUI -->|"SSE + Bearer"| SSE
    WebUI -->|"REST + Bearer"| Bonus
    ExtMCP -->|"Streamable HTTP + Bearer"| MCP
    Eval -->|"POST /api/eval/token"| Auth
    Eval -->|"Direct MCP"| MCP
    Eval -->|"Chat SSE"| SSE

    SSE --> Agent
    Agent -->|"Tool-Calling API"| LLM
    Agent -->|"Official MCP Client<br/>same 8 tools"| MCP
    Bonus -->|"MCP search / REST group tx"| MCP
    MCP -->|"Verified user context"| Core
    Auth --> DB
    Bonus --> DB
    Core --> DB
```

---

## 2. Database Relationships (Live Neon `0005_group_ordering`, 23 Tables incl. `alembic_version`)

Original dataset identifiers (`R001–R120`, `D0001–D3000`) and raw dish spice levels (`0–5`) are preserved verbatim. All migrations `0001`–`0005` are **applied on `qa-preview`, `development`, and `production` Neon**:

- **Catalogue (4 tables):** `restaurants` (`120`), `dishes` (`3,000`), `allergens` (`7`), `dish_allergens` (`3,133`).
- **Identity & Commerce (10 tables):** `users`, `user_profiles`, `auth_tokens`, `user_allergens`, `carts` (with persistent `constraint_*` columns & `version`), `cart_items`, `order_confirmations` (with snapshots + `extra_approval_token_hash`), `orders` (immutable checkout snapshots), `order_items`, `order_status_history` (plus `immutable_lines` / `immutable_totals` DB triggers).
- **Agent, Streaming & Idempotency (5 tables, `0003` + `0004`):** `chat_sessions`, `chat_messages` (bounded scrubbed `structured_payload`), `tool_audit_logs`, `llm_quota_buckets` (`12 RPM / 450 RPD / 6 user RPM`), `chat_request_idempotency` (write-ahead mutation & SHA-256 checkout correlation).
- **Shared Group Ordering (3 tables, `0005_group_ordering`):** `shared_orders`, `shared_order_members`, `shared_order_lines`.
- **Migration tracking (1 table):** `alembic_version`.

**Backward-compatible readiness & fail-closed guard:** `GET /ready` (`backend/app/db/session.py`) accepts a single `alembic_version` in `{"0004_chat_request_idempotency", "0005_group_ordering"}` (requiring all 3 group tables when on `0005`), checks exact catalogue counts (`120 / 3,000 / 7 / 3,133`), and validates production configuration (`mock` LLM, missing/placeholder `GEMINI_API_KEY`, invalid `AGENT_APPROVAL_KEY`, and empty/`*` `CORS_ALLOWED_ORIGINS` fail closed). Every `/api/groups/*` endpoint runs `require_group_ordering_schema`, returning HTTP `503 GROUP_ORDERING_UNAVAILABLE` if invoked before `0005`.

```mermaid
erDiagram
    USERS ||--|| USER_PROFILES : has
    USERS ||--o{ AUTH_TOKENS : owns
    USERS ||--o{ USER_ALLERGENS : excludes
    USERS ||--o| CARTS : owns
    USERS ||--o{ ORDER_CONFIRMATIONS : requests
    USERS ||--o{ ORDERS : places
    USERS ||--o{ CHAT_SESSIONS : starts
    USERS ||--o{ TOOL_AUDIT_LOGS : generates
    USERS ||--o{ CHAT_REQUEST_IDEMPOTENCY : tracks
    USERS ||--o{ SHARED_ORDER_MEMBERS : joins

    RESTAURANTS ||--o{ DISHES : serves
    RESTAURANTS ||--o{ CARTS : selected_in
    RESTAURANTS ||--o{ ORDERS : fulfills
    RESTAURANTS ||--o{ SHARED_ORDERS : hosts

    ALLERGENS ||--o{ DISH_ALLERGENS : tags
    DISHES ||--o{ DISH_ALLERGENS : has
    DISHES ||--o{ CART_ITEMS : referenced_by

    CARTS ||--o{ CART_ITEMS : contains
    ORDER_CONFIRMATIONS ||--o| ORDERS : redeemed_into
    ORDERS ||--o{ ORDER_ITEMS : contains
    ORDERS ||--o{ ORDER_STATUS_HISTORY : tracks

    CHAT_SESSIONS ||--o{ CHAT_MESSAGES : records

    SHARED_ORDERS ||--o{ SHARED_ORDER_MEMBERS : includes
    SHARED_ORDER_MEMBERS ||--o{ SHARED_ORDER_LINES : selects

    USERS {
        uuid id PK
        varchar email UK
        varchar password_hash
        boolean is_eval
        timestamptz created_at
    }
    USER_PROFILES {
        uuid user_id PK
        varchar full_name
        text address
        varchar city
        varchar diet "veg, jain, eggetarian, or nonveg"
        numeric default_budget
    }
    AUTH_TOKENS {
        uuid id PK
        varchar token_hash UK
        uuid user_id FK
        timestamptz expires_at
        timestamptz revoked_at
    }
    RESTAURANTS {
        varchar id PK "R001-R120"
        varchar name
        varchar city
        varchar cuisine
        numeric rating
        boolean is_open
        text description "untrusted catalog text"
    }
    DISHES {
        varchar id PK "D0001-D3000"
        varchar restaurant_id FK
        varchar name "may repeat across IDs"
        numeric price
        varchar veg_type "veg, egg, or nonveg"
        boolean jain_friendly
        int spice_level "0-5 preserved"
        int prep_minutes
    }
    CARTS {
        uuid id PK
        uuid user_id UK
        varchar restaurant_id FK
        int version "optimistic lock"
        numeric constraint_budget
        int constraint_max_eta_minutes
    }
    ORDER_CONFIRMATIONS {
        uuid id PK
        uuid user_id FK
        uuid cart_id FK
        int cart_version
        numeric total
        boolean requires_extra_approval "true above 2000"
        varchar extra_approval_token_hash
        timestamptz expires_at
        timestamptz redeemed_at
    }
    ORDERS {
        uuid id PK
        uuid user_id FK
        varchar restaurant_id FK
        uuid confirmation_id UK
        varchar status "PLACED through DELIVERED or CANCELLED"
        numeric total
        int eta_minutes
        timestamptz placed_at
    }
    CHAT_SESSIONS {
        uuid id PK
        uuid user_id FK
        varchar state
        int version
        uuid active_order_id
        timestamptz expires_at
    }
    CHAT_MESSAGES {
        uuid id PK
        uuid session_id FK
        int seq
        varchar role
        text content
        jsonb structured_payload
    }
    CHAT_REQUEST_IDEMPOTENCY {
        uuid id PK
        uuid user_id FK
        varchar client_request_id
        boolean wrote_mutation
        timestamptz expires_at
    }
    SHARED_ORDERS {
        uuid id PK
        uuid host_user_id FK
        varchar restaurant_id FK
        varchar invite_hash UK
        varchar status "open, expired, or imported"
        int version
        timestamptz expires_at
    }
    SHARED_ORDER_MEMBERS {
        uuid id PK
        uuid shared_order_id FK
        uuid user_id FK
        int slot "anonymous slot number"
    }
    SHARED_ORDER_LINES {
        uuid id PK
        uuid member_id FK
        varchar dish_id FK
        int quantity
        numeric quoted_unit_price
    }
```

> Full column definitions, indexes, check constraints, and snapshot triggers are documented in [docs/DATABASE.md](docs/DATABASE.md), [docs/GROUP_ORDERING.md](docs/GROUP_ORDERING.md), and `backend/app/models/`.

---

## 3. Authentication & Tenant Isolation Flow

All tokens — whether issued by signup/login or `POST /api/eval/token` — use opaque CSPRNG bearer tokens. Raw tokens are **never** stored in the database or logs; only SHA-256 digests are persisted in `auth_tokens`. Passwords use **Argon2id**.

```mermaid
sequenceDiagram
    participant Client as Browser / External MCP / Eval Runner
    participant API as FastAPI Auth (/api/*)
    participant MCP as Streamable HTTP (/mcp)
    participant DB as Neon PostgreSQL 18

    alt Eval Identity
        Client->>API: POST /api/eval/token (diet, allergens, city, budget)
        API->>DB: Insert fresh user (is_eval=true) + profile + token hash
        API-->>Client: 200 JSON bearer token
    else Standard User
        Client->>API: POST /api/auth/signup or /login
        API->>DB: Verify Argon2id hash + store token hash
        API-->>Client: 200 JSON bearer token and profile
    end

    Client->>MCP: Streamable HTTP + Authorization Bearer token
    MCP->>DB: Hash token, verify active and unexpired, load profile
    alt Missing / invalid / expired / revoked
        MCP-->>Client: 401 Unauthorized
    else Valid user context
        MCP->>DB: Scope all cart, confirmation, and order queries to user_id
        MCP-->>Client: Typed MCP JSON-RPC response
    end
```

---

## 4. MCP Server, Pricing & Guardrail Boundary

- **Transport:** Official Python MCP SDK (`mcp==1.30.0`), stateless Streamable HTTP (`stateless=True`, `json_response=True`) at exact path `/mcp`. `/mcp/` returns JSON `404` (no `307` redirect).
- **DNS-rebinding protection:** Enabled with strict allowlist (`PUBLIC_BASE_URL`, non-wildcard `CORS_ALLOWED_ORIGINS`, validated `VERCEL_*` hostnames, optional `MCP_ALLOWED_HOSTS`).
- **Approved C + T2 pricing & ETA:** Catalogue prices are all-inclusive `Decimal` INR (`delivery_fee = platform_fee = tax = 0.00`); ETA = `prep_minutes + min(20, 2 * (quantity - 1)) + ceil(haversine_km * 1.3 * 60 / 25)` with zero dispatch buffer.
- **All 8 MCP tools live & externally verified** (MCP Inspector CLI + Python MCP SDK):
  1. `search_restaurants`
  2. `get_menu`
  3. `add_to_cart` (atomic `Cart.version` bump + persistent `carts.constraint_*`)
  4. `view_cart`
  5. `preview_order` (CSPRNG `confirmation_id` + distinct `extra_approval_token` above ₹2,000.00)
  6. `place_order` (`Cart -> OrderConfirmation -> Order` locks + materialized `clock_timestamp()` CTE redemption)
  7. `track_order` (serverless elapsed-time simulator + immutable checkout snapshots)
  8. `cancel_order` (`PLACED` / `ACCEPTED` only; terminal `CANCELLED`)
- **Bonus endpoints (Phase 7A–7C):**
  - `POST /api/discovery` — deterministic Roman-script Hinglish & Tanglish search parsing + IST meal-period suggestions (`breakfast`, `lunch`, `snacks`, `dinner`, `late_night`) routed strictly through MCP `search_restaurants`.
  - `/api/groups/*` — authenticated REST shared group ordering with 256-bit fragment invites (hashed server-side), anonymous guest slots, 24-hour TTL, max 12 guests, atomic cart import, and pre-`0005` `503` guard.
  - Web Speech API voice input (`en-IN`, `hi-IN`, `ta-IN`) into an editable draft plus read-aloud toggle (`frontend/src/features/bonus/`).

---

## 5. Agent Decision Flow & Order Lifecycle

```mermaid
flowchart TD
    Req["POST /api/chat/stream<br/>Bearer + client_request_id"] --> Idemp["Durable Idempotency & Turn Lease<br/>chat_request_idempotency + chat_sessions"]
    Idemp --> Kind{"Request kind"}
    Kind -->|approval_action| Gate["ApprovalGate (Fernet Vault)<br/>verify preview_ref, Stage 1/2, expiry<br/>write-ahead SHA-256 marker -> MCP place_order"]
    Kind -->|recommendation_action| Card["Typed Card Fast Path<br/>read-only details or single eligible add_one"]
    Kind -->|message| Auth["Deterministic Intent & Guards<br/>cancel grammar, order refs, spice, quantity,<br/>cuisine, vague clarification, named-dish check"]
    Auth --> LLM["LLMProvider Loop (place_order withheld)<br/>MCP tool calls with pre-dispatch guards<br/>and post-fetch ETA, spice, allergen checks"]
    Card --> Save["Scrubbed Persistence + SSE done"]
    Gate --> Save
    Auth -->|"deterministic track/cancel/cart/clarify"| Save
    LLM --> Save
```

- `place_order` is strictly withheld from `LLM_EXPOSED_MCP_TOOLS`. Only explicit user `approval_action` calls (`confirm_order`, plus distinct `confirm_high_value` strictly above ₹2,000.00) can invoke `place_order`.
- All restaurant/dish text is wrapped inside `<untrusted_catalog_data>` delimiters and never grants mutation authority.
- **Phase 6B + 7F agent hardening:** Enforces explicit serving `quantity` (`"for two"`, `"10 paneer biryanis"`), locks requested `cuisine` (`"dessert"` -> `Desserts`), asks clarifying questions directly on vague phrases (`"something nice"`), asks before broadening unavailable named dishes, surfaces saved allergen exclusions explicitly, and disables `Review order` while SSE is streaming.

```mermaid
stateDiagram-v2
    [*] --> PLACED : place_order (0s)
    PLACED --> ACCEPTED : after 30s
    ACCEPTED --> PREPARING : after 90s
    PREPARING --> OUT_FOR_DELIVERY : after 180s
    OUT_FOR_DELIVERY --> DELIVERED : after 300s
    PLACED --> CANCELLED : cancel_order
    ACCEPTED --> CANCELLED : cancel_order
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Authoritative order state lives in PostgreSQL using `clock_timestamp()` after `FOR UPDATE` row locking — zero background threads or sleeps. `CANCELLED` and `DELIVERED` are strictly terminal.

---

## 6. Security & Ownership Boundaries

- **Identity strictly from bearer token:** Never trusts `user_id` from request bodies or tool arguments; foreign orders/sessions/groups return `404` / `ORDER_NOT_FOUND`.
- **Zero raw secrets in DB or logs:** Passwords use Argon2id; bearer tokens, `extra_approval_token`, and group invite secrets store only SHA-256 digests; pending approvals use Fernet (`AGENT_APPROVAL_KEY`); logs redact credentials and confirmation IDs.
- **Two-stage checkout recovery:** `GET /api/chat/checkout-status` reconciles strictly by `idempotency_event` or SHA-256 `orders.confirmation_id` digest — never guesses by restaurant and total.
- **Cross-origin boundary:** Production CORS allowlists the exact frontend Vercel origin only (no `*`, no trailing slash).

---

## 7. Key Architectural Trade-offs

| Decision | Benefit | Trade-off / Mitigation |
|---|---|---|
| **Separate Vercel projects** (`twiggy-genie-web` + `twiggy-genie`) | Clean static CDN caching + independent backend Python 3.12 runtime in `bom1`. | Requires exact `CORS_ALLOWED_ORIGINS` and `VITE_API_BASE_URL` sync (`frontend` is unlinked from GitHub; redeploy via `git archive`). |
| **PostgreSQL (Neon) + SQLAlchemy 2.x + Alembic (`0005`)** | True row-level locking (`FOR UPDATE`), atomic confirmation redemption, durable group ordering & quota buckets. | Cold starts handled by `/ready` & pooled connections (`DB_POOL_SIZE=1`). |
| **Interchangeable `LLMProvider` (`gemini-3.5-flash-lite`)** | Zero vendor lock-in; offline `mock` provider keeps CI fast and free. | Free-tier limits (`15 RPM / 500 RPD`) require pacing (`--pace 50`) for bulk evals. |
| **Same `/mcp` tool path for Genie & external clients** | Guarantees contract parity with organizer's 15 hidden MCP tasks and zero shadow business rules. | Slight protocol overhead per tool call, mitigated by in-process `ASGITransport`. |
| **Dual `0004`/`0005` `/ready` + fail-closed `/api/groups`** | Zero-downtime rollout before running migration `0005`. | Temporary `503` on `/api/groups` during pre-migration window only. |
| **Preserve `spice_level = 0` & duplicate dish names** | Faithful to source dataset; zero silent data mutation. | Agent/UI keys strictly by `dish_id` and clarifies ambiguous dish names. |
