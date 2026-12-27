# Twiggy Genie — Vercel Deployment Guide

**Status:** Backend production live at `https://twiggy-genie-seven-delta.vercel.app` (`main` @ `066a5a7`, Neon `production` branch `br-rough-fog-bi42g6xm` at `0002_checkout_context`). Isolated **Preview** deployed on `feature/genie-agent` (`84b53a6`) at `https://twiggy-genie-git-feature-genie-agent-musthafa-sm-s-projects.vercel.app` backed by Neon `qa-preview` (`br-shy-cloud-biq6nsd0`, parent `br-odd-morning-bizz7i5o`, schema **`0004_chat_request_idempotency`**), with separate frontend project `twiggy-genie-web` (`https://twiggy-genie-web-snowy.vercel.app`) pointed at the backend preview. **Production promotion awaits owner GO** — see Section 22 for the verified ordered rollout procedure.
**Last Verified:** 2026-12-27 (Phase 5E.2-B deployed preview verification; historical Phase 2C notes below preserved for audit context).

> **Important:** Nothing in this guide claims guaranteed free hosting or guaranteed uptime. Verify your Vercel plan limits and Neon compute/storage quotas directly in each provider's dashboard before committing to keep the submission online through **31 January 2027**.

---

## 1. Final Deployment Architecture

| Layer | Platform / Technology |
|---|---|
| Frontend *(Phase 5)* | React + TypeScript + Vite + Tailwind CSS on Vercel |
| Backend *(Phase 2)* | FastAPI (`backend/app/main.py`) on Vercel Functions (Fluid Compute, Python 3.12) |
| MCP Server *(Phase 2B)* | Official Python MCP SDK (`mcp==1.30.0`, stateless Streamable HTTP, JSON responses) at exact `/mcp` |
| Database | Neon PostgreSQL (separate **development** and **production** branches) |
| AI Provider *(Phase 5)* | Gemini API (backend-only `GEMINI_API_KEY`) |
| Source & CI | GitHub (`MusthabaSM/twiggy-genie`) → Vercel Git integration |

**Recommended rollout:**
1. **Now (Phase 2 early smoke test):** Single Vercel project with **Root Directory = `backend`** (zero-config FastAPI — no root `vercel.json` yet while `frontend/` does not exist).
2. **Phase 5 (single public submission domain):** Either migrate to **Vercel Services (Beta)** via a single root `vercel.json` (`services` + `rewrites`, *not* deprecated `experimentalServices`) **or** add a second `frontend/` Vercel project with rewrites pointing to the backend URL (see Section 17).

Docker is **optional** for local portability and is **not required** for Vercel deployment. No Docker files are needed for the Vercel smoke test.

---

## 2. Vercel Compatibility Findings

Verified against official Vercel docs (`frameworks/backend/fastapi`, `functions/runtimes/python`, `mcp/build`, `services`, `limitations`, `deployment-protection`) and local static inspection:

| Check | Status | Verified Finding |
|---|---|---|
| Python version | Compatible | `backend/pyproject.toml` pins `>=3.12,<3.13`; Vercel defaults to **Python 3.12** (supports 3.12–3.15). |
| Dependency install | Compatible | Vercel natively reads `backend/pyproject.toml` and `backend/uv.lock` using `uv`. |
| Entrypoint | Compatible | `backend/app/main.py` exposes top-level `app` (`FastAPI`); Vercel scans `app/main.py` natively when Root Directory is `backend`. |
| Bundle size | Compatible | Local `.venv/Lib/site-packages` (including dev packages) is **85.73 MB**, well below Vercel's **500 MB** uncompressed Python Function limit. |
| SQLAlchemy + psycopg 3 | Compatible (tune pool) | Synchronous `psycopg[binary]==3.3.11` works in Python 3.12; reduce per-instance pool size for serverless scaling (Section 8). |
| FastAPI lifespan | Compatible | Supported on Fluid Compute; shutdown `SIGTERM` window is capped at **500 ms** and shutdown logs may not appear. |
| MCP Streamable HTTP | Compatible | `backend/app/mcp_server/server.py` already uses `StreamableHTTPSessionManager(stateless=True, json_response=True)` — matches Vercel's serverless MCP requirement. |
| Exact `/mcp` path | Compatible | Mounted via `_ExactPathASGIRoute("/mcp", ...)` with zero trailing-slash redirect (`307`). Do **not** enable `trailingSlash: true` in any Vercel config and do **not** rename `/mcp` to `/api/mcp`. |
| Streaming / SSE | Compatible | ASGI `StreamingResponse` / SSE supported on Fluid Compute. Default `maxDuration` is **300 s** (Hobby max `300 s`; Pro/Enterprise up to `800 s` default / `1,800 s` beta). |
| `data/` outside `backend/` | Safe at runtime | API endpoints read PostgreSQL only; `data/twiggy_genie_v1/` is read solely by manual CLI seeding (`scripts/seed_database.py`). |
| Local Vercel CLI | Not installed | Not required for GitHub-connected deployments; do not install without owner authorization. |

### Required Future Code Adjustments (Do NOT Edit During Codex Phase 2B)

1. **`PUBLIC_BASE_URL` / Preview Host check (`backend/app/mcp_server/server.py` — updated in Phase 2.5A):** `transport_security()` keeps DNS-rebinding protection enabled (`enable_dns_rebinding_protection=True`) and trusts loopback hosts, explicit non-wildcard `CORS_ALLOWED_ORIGINS`, `PUBLIC_BASE_URL`, Vercel system env hostnames (`VERCEL_PROJECT_PRODUCTION_URL`, `VERCEL_BRANCH_URL`, `VERCEL_URL`), and optional comma-separated `MCP_ALLOWED_HOSTS`. Every hostname is strictly validated (no scheme in Vercel/`MCP_ALLOWED_HOSTS` vars, no path/userinfo/whitespace, no wildcards); untrusted `Host` headers still fail with HTTP **`421`**, and arbitrary request headers are never trusted.
2. **Engine init without `DATABASE_URL` (`backend/app/db/session.py`):** `engine` initializes at module import time and raises `ValueError` if `DATABASE_URL` is blank. Ensure `DATABASE_URL` is configured in Vercel before the first build (or defer creation in a future refactor).
3. **Serverless DB pool tuning:** Current defaults (`DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=5`) allow up to 10 connections per warm instance. Override via env vars on Vercel (`DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=2`, `DB_POOL_RECYCLE=180`, `DB_POOL_PRE_PING=true`, `DB_CONNECT_TIMEOUT=10`) or adopt `NullPool` when routing through Neon's PgBouncer pooler.

---

## 3. Recommended Project Root Directory (Phase 2 Backend)

- **Root Directory:** `backend`
- Why: Isolates `pyproject.toml`, `uv.lock`, and `app/main.py` cleanly; keeps `data/`, `tests/`, `docs/`, `scripts/`, and root `.env` outside the uploaded function bundle.
- `backend/.vercelignore` is included to guard against accidental CLI uploads of `.venv/`, caches, or local `.env*` files.
- **No `vercel.json` is added yet** because zero-config FastAPI routing serves `/health`, `/ready`, `/api/*`, and exact `/mcp` natively without risk of conflicting rewrite rules. Do not add a root `vercel.json` referencing `frontend/` until `frontend/` exists.

---

## 4. Framework Preset

- **FastAPI** (auto-detected by Vercel from `backend/pyproject.toml` and `backend/app/main.py`).

---

## 5. Installation Configuration

- Leave **Install Command** at default (auto-detected `uv` using `backend/pyproject.toml` + `backend/uv.lock`).
- Confirm `backend/pyproject.toml` and `backend/uv.lock` are committed before deploying.

---

## 6. Build Configuration

- Leave **Build Command** and **Output Directory** at default (empty / auto-managed by Vercel's FastAPI builder).
- Do **not** run `alembic upgrade head` or `scripts/seed_database.py` in the Vercel Build Command or function startup/lifespan.

---

## 7. Environment Variable Checklist (From `.env.example` Only)

Never commit `.env`, never paste secrets into docs/logs, and never expose backend secrets via `VITE_*` variables.

### Backend-Only — Required on Vercel (Production & Preview)

| Variable | Preview (Dev Neon) | Production (Prod Neon) | Notes |
|---|---|---|---|
| `APP_ENV` | `preview` (or `development`) | `production` | Controls reported environment in `/health`. |
| `DATABASE_URL` | **Neon dev pooled URL** | **Neon prod pooled URL** | `postgresql+psycopg://...` (or `postgresql://...`, normalized automatically) with `sslmode=require`. Use `-pooler` host for runtime. Mark **Sensitive**. |
| `PUBLIC_BASE_URL` | Exact Preview / Branch URL | Exact Production URL (`https://<domain>`) | **Critical for `/mcp`** (`transport_security()` DNS-rebinding allowlist). No trailing slash or credentials. |
| `CORS_ALLOWED_ORIGINS` | Preview frontend/backend origins | Exact Production origin (`https://<domain>`) | Comma-separated or JSON list; do not use `*` with credentials. |
| `DB_POOL_SIZE` | `1` | `1` | Conservative serverless limit per instance. |
| `DB_MAX_OVERFLOW` | `2` | `2` | Bounds burst connections per instance. |
| `DB_POOL_RECYCLE` | `180` | `180` | Recycles idle connections under Neon/serverless lifecycles. |
| `DB_POOL_PRE_PING` | `true` | `true` | Validates connections before checkout. |
| `DB_CONNECT_TIMEOUT` | `10` | `10` | Bounded cold-connect wait (seconds). |

### Backend-Only — Optional / Phase-Specific

| Variable | Default | Scope | Notes |
|---|---|---|---|
| `LOG_LEVEL` | `INFO` | Preview & Prod | `INFO` recommended in production (`DEBUG` prohibited if verbose). |
| `MCP_ALLOWED_HOSTS` | *(empty)* | Optional | Optional comma-separated exact custom hostnames (no scheme, path, or wildcard) trusted by `/mcp` DNS-rebinding protection. |
| `VERCEL_PROJECT_PRODUCTION_URL`, `VERCEL_BRANCH_URL`, `VERCEL_URL` | *(set by Vercel)* | Auto-provided | Read automatically by `transport_security()` and strictly validated; add `https://<host>` origin when present. |
| `AUTH_TOKEN_TTL_HOURS` | `72` | Preview & Prod | Opaque bearer TTL for standard accounts. |
| `EVAL_TOKEN_TTL_HOURS` | `24` | Preview & Prod | Opaque bearer TTL for `/api/eval/token` identities. |
| `EVAL_DEFAULT_BUDGET` | *(empty = `None`)* | Preview & Prod | Leave empty so omitted budget imposes no hidden cap. |
| `AUTH_RATE_LIMIT_PER_MINUTE` | `60` | Preview & Prod | Per-instance sliding-window limiter (`M-12`: resets per serverless instance/cold start; LLM quotas use shared PostgreSQL `llm_quota_buckets`). |
| `EVAL_TOKEN_RATE_LIMIT_PER_MINUTE` | `120` | Preview & Prod | Per-instance limiter; keep generous for automated evals. |
| `CONFIRMATION_TTL_MINUTES` | `10` | Phase 3+ | Preview confirmation lifetime. |
| `EXTRA_APPROVAL_THRESHOLD_INR` | `2000` | Phase 3+ | Extra approval required when `total > ₹2,000.00` (exact `Decimal`). |
| `DELIVERY_SPEED_KMH` | `25` | Phase 2B+ | Simulated travel speed (km/h); no dispatch buffer (C + T2). |
| `DELIVERY_ROAD_FACTOR` | `1.3` | Phase 2B+ | Haversine road-distance multiplier (`>= 1.0`); all-inclusive ₹0 fees/tax. |
| `ORDER_STAGE_SECONDS_*` | `30/90/180/300` | Phase 4+ | `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED` intervals. |
| `LLM_PROVIDER` | `gemini` | Phase 5+ | Interchangeable provider selector. |
| `GEMINI_API_KEY` | *(secret)* | Phase 5+ (Backend ONLY) | Mark **Sensitive**. **Never** prefix with `VITE_`. |
| `LLM_MODEL` (alias `GEMINI_MODEL`) | `gemini-3.5-flash-lite` | Phase 5+ | Verified accessible on free-tier Google AI Studio project (`gemini-2.5-flash` deprecated / auto-routes). Confirm pricing before paid use. |
| `OPENAI_API_KEY` / `OPENAI_MODEL` / `OPENAI_BASE_URL` | *(empty)* | Optional | Only if switching LLM provider away from Gemini. |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | *(empty)* | Optional | Only if switching LLM provider away from Gemini. |

### Local-Only (Not Required on Vercel Runtime)

- `APP_HOST`, `APP_PORT` — used only by local `uvicorn`.
- `DATASET_DIR` — used only by local/manual CLI seed (`scripts/seed_database.py`).

### Future Frontend-Public Variables (Phase 5 `frontend/` Only)

- `VITE_API_BASE_URL` — Leave empty (`""`) if frontend and backend share one public domain via Services/rewrites (recommended relative `/api/...`), or set to the public backend HTTPS origin if hosted on two separate domains. **Publicly bundled into browser JS — never store secrets, `DATABASE_URL`, tokens, or `GEMINI_API_KEY` in any `VITE_*` variable.**

---

## 8. Development Database Usage (Neon Dev Branch — Historical Baseline)

- *Historical Phase 3D note (2026-12-24):* dev Neon was upgraded to `0002_checkout_context` (`14` application tables, `120` restaurants, `3,000` dishes, `7` allergens, `3,133` dish-allergen links).
- **Current local release target:** **`0004_chat_request_idempotency`** (`20` tables total after additive `0003_agent_conversations` + `0004_chat_request_idempotency`). Do **not** upgrade shared Neon until owner-authorized (Section 22).
- Runtime uses the Neon **pooled** (`-pooler`) connection string with `sslmode=require`.
- Migrations use the Neon **direct** (non-pooler) connection string temporarily in your local shell — never run migrations automatically inside Vercel requests.

---

## 9. Production Database Preparation (Archived Phase 3 Bootstrap + Current Upgrade Reference)

> **Current upgrade procedure:** Follow **Section 22** (expects **`0004_chat_request_idempotency (head)`** and full `/ready` fields). The snippet below documents the original empty-branch bootstrap (`seed_database.py` is idempotent).

Do **not** run these until the owner confirms the exact intended production branch and explicitly authorizes production setup:

1. **Verify the existing Neon production branch:** Inspect branch name, database name, and existing table state before running any command — never assume it is empty or overwrite existing data.
2. In a local PowerShell session, point `DATABASE_URL` **temporarily** to the verified **direct** (non-pooler) production URL (never write it to Git or print it):
   ```powershell
   Set-Location backend
   $env:DATABASE_URL = "<paste-neon-prod-direct-url-locally>"
   try {
       .\.venv\Scripts\python.exe -B -m alembic upgrade head
       .\.venv\Scripts\python.exe -B -m alembic current   # expect: 0004_chat_request_idempotency (head)
       .\.venv\Scripts\python.exe -B -m alembic check     # expect: No new upgrade operations detected.
       .\.venv\Scripts\python.exe -B ..\scripts\seed_database.py
       .\.venv\Scripts\python.exe -B ..\scripts\seed_database.py  # idempotency check: 0 inserts
   } finally {
       Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
   }
   ```
3. Store the production **pooled** (`-pooler`) Neon URL in Vercel → **Production** `DATABASE_URL` only.
4. Verify post-deploy readiness via `GET https://<prod-domain>/ready` → expects HTTP `200` with `{"status":"ready","database":"connected","catalogue":"ready","schema":"compatible","configuration":"ready"}` (confirms DB connectivity, required catalogue/commerce/chat tables, `0004_chat_request_idempotency`, exact `120 / 3000 / 7 / 3133` counts, and production config without exposing credentials). When DB/schema checks fail before config validation runs, `/ready` returns HTTP `503` with `"configuration": "unchecked"`.
5. Confirm `users`, `user_profiles`, `auth_tokens`, `carts`, `orders` contain no stray test accounts before submission.

---

## 10. GitHub Integration Steps (Vercel Dashboard)

1. Sign in to Vercel → **Add New → Project** → import `MusthabaSM/twiggy-genie`.
2. Set **Root Directory** to **`backend`**.
3. Confirm **Framework Preset** = **`FastAPI`**.
4. Leave Build/Install/Output overrides empty (auto `uv` + `app/main.py`).
5. Under **Environment Variables**, add the Backend-Only variables from Section 7 separately for **Production** (prod Neon) and **Preview** (dev Neon).
6. Under **Settings → Deployment Protection**, **disable Vercel Authentication / Password Protection** for Production (and any shared evaluator URL) so organizers and external MCP clients can reach `/`, `/api/eval/token`, and `/mcp` without a Vercel login wall. Application-level bearer auth remains enforced on all protected routes and `/mcp`.
7. Set Production Branch to `main` (deploy only after merging verified code into `main`).

---

## 11. Public URL Routing

Exact paths that must remain intact (no `/api/mcp` rename, no trailing-slash redirect):

- `GET /health`
- `GET /ready`
- `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout`
- `GET /api/profile`, `PATCH /api/profile`
- `POST /api/eval/token`
- `GET /api/restaurants` *(Phase 2B)*, `GET /api/restaurants/{restaurant_id}/menu` *(Phase 3B)*
- `GET /api/cart`, `POST /api/cart/items`, `PATCH /api/cart/items/{dish_id}`, `DELETE /api/cart/items/{dish_id}` *(Phase 3B)*
- `GET /api/orders`, `GET /api/orders/{order_id}`, `POST /api/orders/{order_id}/cancel` *(Phase 3C)*
- `POST /api/orders/preview`, `POST /api/orders/place` *(Phase 3B)*
- `POST / GET / DELETE / OPTIONS /mcp` *(exact path, Streamable HTTP)*
- `POST /api/chat/stream` *(Phase 5 SSE)*

Confirm routing preserves: `Authorization` header, HTTP methods, raw JSON request body, JSON-RPC messages, `Content-Type` / `Accept` / `Mcp-Session-Id` / `Mcp-Protocol-Version` headers, and chunked/SSE streaming responses.

---

## 12. MCP Authentication Compatibility

- `POST /api/eval/token` returns `{"token": "<opaque-bearer-token>"}` and works directly as `Authorization: Bearer <token>` on `/mcp`.
- `backend/app/mcp_server/server.py` validates tokens via shared `app.core.auth.authenticate_access_token`, strips `Authorization` before forwarding scope into the SDK session manager, returns HTTP `401` (`WWW-Authenticate: Bearer`) on missing/invalid/expired/revoked tokens, and uses `stateless=True, json_response=True` so requests succeed across arbitrary cold/warm serverless instances.
- Set `PUBLIC_BASE_URL` strictly to the public HTTPS origin (or rely on validated `VERCEL_PROJECT_PRODUCTION_URL` / `VERCEL_BRANCH_URL` / `VERCEL_URL` + optional `MCP_ALLOWED_HOSTS`) so `TransportSecuritySettings` accepts the incoming `Host` header (avoiding HTTP `421`). Arbitrary request headers are never added to the allowlist.
- Trailing-slash `/mcp/` returns an explicit JSON `404` (no `307` redirect); `/mcp/mcp` returns `404`.

---

## 13. Streaming Considerations

- Fluid Compute supports ASGI `StreamingResponse` / SSE (`text/event-stream`).
- Set `Cache-Control: no-cache, no-store` and `X-Accel-Buffering: no` on SSE responses (already set on `/mcp`).
- Default `maxDuration = 300 s` covers normal multi-turn Gemini tool calls. Enforce bounded per-turn tool-step caps (e.g., 8 steps) and upstream LLM timeouts well below `300 s`.
- Plan Phase 5 SSE reconnection / graceful retry handling in the React UI and optional lightweight polling fallback for order tracking updates.

---

## 14. Deployment Smoke Tests (Post-Deploy — Not Executed Yet)

Run once authorized after the first Vercel deployment:

1. `GET https://<url>/health` → `200`, `status: "ok"`, `X-Request-ID` present.
2. `GET https://<url>/ready` → `200`, `status: "ready"`, `database: "connected"`, `catalogue: "ready"`.
3. `POST https://<url>/api/eval/token` with `{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}` → `200`, exact `{"token":"..."}` (never log full token!).
4. `GET https://<url>/api/profile` with `Authorization: Bearer <token>` → `200`, matches diet/allergens/city/budget.
5. `POST https://<url>/mcp` without `Authorization` → `401` + `WWW-Authenticate: Bearer` (**no `307` redirect**, **no `421` Host error**, **no Vercel login HTML**!).
6. Real external MCP client (MCP Inspector / Python Streamable HTTP client) connected to `https://<url>/mcp` with the eval bearer token executes `initialize` → `tools/list` → `tools/call(search_restaurants)`.
7. Clean up or keep only synthetic eval identities isolated from demo accounts (and never test destructive operations on production).

---

## 15. Rollback Procedure

1. **Instant app rollback:** Vercel Dashboard → **Deployments** → select previous healthy Production deployment → **Promote to Production** (or **Instant Rollback**).
2. **Git revert:** Revert the offending commit on `main` (never force-push or rewrite history) and let Vercel redeploy.
3. **Database rollback:** Both `0001_commerce` and `0002_checkout_context` intentionally refuse destructive downgrades. Recover schema issues via reviewed forward migrations or Neon Point-in-Time Restore / branching (verify retention window on your Neon plan).

---

## 16. Serverless Limitations & Later-Phase Recommendations

| Area | Serverless Risk | Recommendation (Later Phases) |
|---|---|---|
| DB connection pooling | Warm instances multiply `pool_size + max_overflow` | Set `DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=2`, use Neon `-pooler` host (consider `NullPool` in Phase 3 if scaling spikes). |
| Cold starts | First request after idle incurs Python + Neon wake latency | Keep imports lean; set reasonable client timeouts; check Neon autosuspend setting. |
| MCP sessions | Successive requests may hit different instances | Already mitigated: `stateless=True, json_response=True`. Keep all state in PostgreSQL. |
| Cart / conversation state | Memory is ephemeral per instance | Persist **all** carts, confirmations, orders, chat sessions, messages, and audit logs in PostgreSQL (Phases 3–5). |
| Order simulator | No persistent background worker daemon | Implemented: deterministic timestamp-based progression from `Order.created_at` (`backend/app/services/orders.py`) with bounded, visibility-aware UI polling (`useOrderPolling.ts`). |
| Rate limiting | In-memory limiter resets per instance/cold start | Acceptable for initial competition smoke test; consider DB-backed counters or Vercel Firewall/WAF if abuse arises. |
| Filesystem | Read-only except ephemeral `/tmp` | Never write persistent files, logs, or SQLite DBs to disk on Vercel. |
| Shutdown | 500 ms `SIGTERM` window | Keep lifespan cleanup minimal (`engine.dispose()` + manager exit). |
| Request concurrency | Synchronous SQLAlchemy blocks worker thread during DB I/O | Keep queries short/indexed and avoid holding DB sessions open across external LLM calls! |

---

## 17. Frontend Integration & Production Deployment Architecture (Phase 5E.1)

### Option Comparison

| Option | Topology | `/mcp` URL & Auth Impact | SSE & CORS Impact | Risk / Recommendation |
|---|---|---|---|---|
| **Option A (Recommended for Release)** | **Two Vercel projects:** keep existing Backend project (`Root Directory: backend/`) at `https://twiggy-genie-seven-delta.vercel.app`; add Frontend project (`Root Directory: frontend/`, `frontend/vercel.json`) calling backend directly via `VITE_API_BASE_URL` | **Zero change** — exact live `/mcp` URL, `PUBLIC_BASE_URL`, and `Authorization` bearer handling stay untouched | Direct browser-to-backend HTTPS eliminates external-rewrite header stripping and proxy SSE buffering; exact `CORS_ALLOWED_ORIGINS` (already wired in `app/main.py`) allows only the frontend origin | **Lowest risk — recommended.** Independent preview/production rollbacks; zero Beta migration risk on live project. |
| **Option B (Vercel Services Beta)** | Root `vercel.json` with `services` (`frontend/` + `backend/`) and changing live project `Root Directory` to `.` | Same single domain, but requires migrating the live backend Vercel project onto a Beta schema | Same-origin (zero CORS), but `/mcp` exact-path + SSE headers must be re-verified on Services Beta | **Deferred** — avoid migrating the live graded `/mcp` project to Beta right before submission. |
| **Option C (External `vercel.json` Rewrites)** | Separate Frontend project proxying `/api/*`, `/mcp`, `/health`, `/ready` via external URL rewrites | External rewrites can alter `Host` (triggering MCP `421` DNS-rebinding rejection) or drop/rewrite `Authorization` | External proxy layer adds risk of buffering SSE frames or altering streaming timeouts | **Not recommended.** |

`frontend/vercel.json` implements **Option A** with strict security headers and an SPA fallback rewrite that explicitly excludes `/assets/*`, `/favicon.svg`, `/icons.svg`, `/robots.txt`, `/sitemap.xml`, `/api/*`, `/mcp*`, `/health`, and `/ready`.

### Option A SPA Route Verification
- Verified locally with `vite preview` serving the production `dist/` bundle: `/`, `/login`, `/signup`, `/onboarding`, `/profile`, `/orders`, `/orders/:orderId`, and `/c/:conversationId` resolve through the SPA fallback cleanly.
- Verified `frontend/dist/` contains zero hardcoded app `localhost`/`127.0.0.1` URLs, zero secrets, and zero eval-only intent strings (the sole `localhost` string inside `index-*.js` is React Router's internal `new URL("http://localhost")` fallback when `window.location.origin === "null"`).
- Main JS chunk remains strictly below Vite's `500 kB` threshold (`491.92 kB` / `154.39 kB` gzip) with lazy chunks for `ChatWorkspace`, `CheckoutSheet`, `OrdersPage`, `OrderDetailPage`, and `useOrderPolling`.

---

## 18. Availability Considerations Through 31 January 2027

The organizer requires the submitted URL to remain online through **31 January 2027**:

- **Vercel plan limits:** Verify bandwidth, function invocation, Active CPU / Fluid Compute hours, and build minute quotas in your Vercel dashboard (free Hobby quotas are usage-capped and non-SLA).
- **Neon limits:** Verify storage, CU-hours, active compute hours, autosuspend wake latency, and project expiration rules on your Neon plan so the production database is not paused/exhausted during organizer hidden MCP grading.
- **Gemini API quota:** Monitor API quota and spend caps before running the 25–40 intent eval suite and leaving the live demo accessible through 31 Jan 2027.
- **Monitoring:** Periodically verify `/health` and `/ready` (and avoid deploying breaking edits after submission lock). Keep secrets rotatable without changing URLs.

---

## 19. Complete Environment Variable Audit (Phase 5E.1 — Keys Only, Never Values)

> Local `.env` presence: `AGENT_APPROVAL_KEY`, `DATABASE_URL`, `GEMINI_API_KEY`, `LLM_MODEL`, `LLM_PROVIDER` (`PRESENT`).
> Local `.env.production.local` presence: `DATABASE_URL` (`PRESENT`).
> Local `frontend/.env.local`: absent (local Vite dev uses the built-in proxy).

| Variable | Req/Opt | Layer | Dev / Prod | Purpose / Default | Owner Action Before Deploy |
|---|---|---|---|---|---|
| `DATABASE_URL` | **Req** | Backend | Both | PostgreSQL URL normalized to `postgresql+psycopg://` (`sslmode=require` preserved on `.neon.tech`) | Confirm pooled Neon `-pooler` URL in Vercel Prod/Preview; direct URL only for migrations |
| `AGENT_APPROVAL_KEY` | **Req** (for chat) | Backend | Both | Stable Fernet key encrypting pending approval bindings (missing → `503 APPROVAL_VAULT_UNCONFIGURED`, never crashes `/health`/`/mcp`) | **Generate & set** distinct Sensitive key on Vercel Prod & Preview (never rotate mid-approval) |
| `GEMINI_API_KEY` | **Req** (for live LLM) | Backend | Both | Google AI Studio / Gemini key; missing fails explicitly (never falls back to `mock`) | **Set** Sensitive key on Vercel Prod & Preview |
| `LLM_PROVIDER` | Opt | Backend | Both | Default `gemini` (`gemini` \| `mock` supported) | Confirm `gemini` on Vercel Prod (never `mock`) |
| `LLM_MODEL` / `GEMINI_MODEL` | Opt | Backend | Both | Default `gemini-3.5-flash-lite` | Optional override; verify free-tier/paid quota |
| `APP_ENV` | Opt | Backend | Both | Default `development` | Set `production` on Vercel Prod |
| `PUBLIC_BASE_URL` | **Req** (Prod MCP) | Backend (`mcp_server/server.py`) | Prod | Exact backend HTTPS origin trusted by MCP DNS-rebinding protection | Keep `https://twiggy-genie-seven-delta.vercel.app` |
| `CORS_ALLOWED_ORIGINS` | **Req** (Option A) | Backend | Both | Comma-separated or JSON list (default `localhost:5173,localhost:8000`) | **Add** exact Frontend Vercel origin (no `*`, no trailing slash) |
| `MCP_ALLOWED_HOSTS` | Opt | Backend (`mcp_server/server.py`) | Prod | Comma-separated exact extra hostnames (no scheme/wildcards) | Leave empty unless custom domain added |
| `VERCEL_URL` / `VERCEL_BRANCH_URL` / `VERCEL_PROJECT_PRODUCTION_URL` | Auto | Backend (`mcp_server/server.py`) | Vercel | Automatically populated by Vercel; validated & added to MCP allowlist | None (platform-managed) |
| `MCP_PATH` | Opt | Backend | Both | Default `/mcp` (exact path, no trailing slash) | Keep `/mcp` |
| `MCP_INTERNAL_BASE_URL` | Opt | Backend | Both | Empty → in-process `ASGITransport` mode (recommended on Vercel) | Leave empty |
| `MCP_TIMEOUT_SECONDS` | Opt | Backend | Both | Default `20.0` | Keep default |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | Opt | Backend | Prod | Defaults `5` / `5` | Set `1` / `2` on Vercel Fluid Compute with Neon `-pooler` |
| `DB_POOL_TIMEOUT` / `DB_POOL_RECYCLE` / `DB_POOL_PRE_PING` / `DB_CONNECT_TIMEOUT` | Opt | Backend | Both | Defaults `30` / `300` / `true` / `10` | Set `DB_POOL_RECYCLE=180` on Vercel |
| `DELIVERY_SPEED_KMH` / `DELIVERY_ROAD_FACTOR` | Opt | Backend | Both | Defaults `25.0` / `1.3` (approved C+T2 policy) | Keep defaults |
| `ORDER_STAGE_SECONDS_ACCEPTED` / `PREPARING` / `OUT_FOR_DELIVERY` / `DELIVERED` | Opt | Backend | Both | Defaults `30` / `90` / `180` / `300` (strictly increasing) | Keep defaults in Prod (never fast staging overrides!) |
| `CONFIRMATION_TTL_MINUTES` | Opt | Backend | Both | Default `10` (1–60) | Keep default |
| `EXTRA_APPROVAL_THRESHOLD_INR` | Fixed | Backend | Both | Validated strictly `2000.00` (matches DB check constraint) | Do not override |
| `AUTH_TOKEN_TTL_HOURS` / `EVAL_TOKEN_TTL_HOURS` | Opt | Backend | Both | Defaults `72` / `24` | Keep defaults |
| `EVAL_DEFAULT_BUDGET` | Opt | Backend | Both | Default `None` (no cap when omitted) | Leave empty |
| `AUTH_RATE_LIMIT_PER_MINUTE` / `EVAL_TOKEN_RATE_LIMIT_PER_MINUTE` | Opt | Backend | Both | Defaults `60` / `120` | Keep defaults |
| `LLM_TIMEOUT_SECONDS` | Opt | Backend | Both | Default `30.0` | Keep default |
| `AGENT_TURN_DEADLINE_SECONDS` / `AGENT_CLEANUP_RESERVE_SECONDS` | Opt | Backend | Both | Defaults `120.0` / `15.0` (under Fluid Compute `300s`) | Keep defaults |
| `AGENT_MAX_TOOL_ITERATIONS` / `AGENT_MAX_OUTPUT_TOKENS` / `AGENT_MAX_TOOL_RESULT_CHARS` | Opt | Backend | Both | Defaults `8` / `1024` / `16000` | Keep defaults |
| `AGENT_SESSION_TTL_HOURS` / `AGENT_MAX_HISTORY_MESSAGES` | Opt | Backend | Both | Defaults `24` / `20` | Keep defaults |
| `AGENT_RPM_LIMIT` / `AGENT_RPD_LIMIT` / `AGENT_USER_RPM_LIMIT` | Opt | Backend | Both | Defaults `12` / `450` (Pacific day key) / `6` | Raise only if paid Gemini tier is enabled |
| `LOG_LEVEL` | Opt | Backend | Both | Default `INFO` | Keep `INFO` |
| `DATASET_DIR` | Opt | Backend | Both | Default `data/twiggy_genie_v1` | Keep default |
| `APP_NAME` / `APP_HOST` / `APP_PORT` | Opt | Backend | Local | Defaults `Twiggy Genie API` / `0.0.0.0` / `8000` | Local only |
| `VITE_API_BASE_URL` | **Req** (Prod Option A) | Frontend (build-time!) | Both | Empty in local dev (Vite proxy) | **Set** `https://twiggy-genie-seven-delta.vercel.app` (no trailing slash) on Frontend Vercel project |
| `OPENAI_*` / `ANTHROPIC_*` | Unused | Placeholder | — | Reserved in `.env.example` only; `config.py` supports `gemini` & `mock` | Leave empty |

---

## 20. Disposable PostgreSQL 18 Migration Rehearsal (`0002` → `0003` → `0004`)

Rehearsed strictly against an isolated temporary **PostgreSQL 18** cluster (`rehearsal_upgrade` and `rehearsal_fresh`; **zero Neon access**, cluster destroyed on exit):

- **Pre-upgrade state (`0002_checkout_context`):** Seeded full catalogue (`120` restaurants, `3,000` dishes, `3,133` dish-allergen links) plus synthetic `users (1)`, `user_profiles (1)`, `carts (1)`, `cart_items (1)`, `order_confirmations (1)`, `orders (1)`, `order_items (1)`, and `order_status_history (1)`.
- **Upgrade result:** `0002_checkout_context` → **`0004_chat_request_idempotency (head)`** succeeded cleanly; second `alembic upgrade head` was idempotent; **`alembic check` reported `No new upgrade operations detected` (0 drift)**.
- **Preservation & compatibility:** All 8 pre-existing table row counts and `orders.total` matched identically; **zero columns altered on existing `0002` tables** (`orders` columns identical); snapshot triggers `immutable_lines` and `immutable_totals` remained active; existing `0002` catalogue/order queries succeeded unchanged.
- **Additive schema (20 tables total):** Added `chat_sessions` (4 indexes, 2 FKs), `chat_messages` (2 indexes, 1 FK), `tool_audit_logs` (2 indexes, 2 FKs), `llm_quota_buckets` (1 index, 0 FKs), and `chat_request_idempotency` (3 indexes, 2 FKs).
- **Fresh `base` → `head` check:** Identical 20-table set and `alembic check` `0` drift in an isolated subprocess.
- **Backward compatibility / rollback:** Live `066a5a7` backend (`0002`) remains schema-compatible after upgrading Neon to `0004` because `0003` and `0004` are purely additive. Before upgrading Neon, verify a Neon Point-in-Time Restore window or create a Neon snapshot branch; never run destructive downgrades.

---

## 21. Serverless & Streaming Readiness Checklist

| Check | Status / Design |
|---|---|
| Short DB sessions / connection cleanup | `POST /api/chat/stream` authenticates in a detached short session closed before SSE begins; `SqlAlchemyConversationStore` closes every session before LLM/MCP awaits; lifespan calls `engine.dispose()`. |
| Pool sizing | Use Neon `-pooler` URL with `DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=2`, `DB_POOL_RECYCLE=180`, `DB_POOL_PRE_PING=true`. |
| Cancellation & leak safety | Single owning producer `asyncio.Task` inside `chat.py` guarantees `McpToolClient` LIFO cleanup and DB turn-lease release on disconnect; frontend aborts active fetches on unmount/logout. |
| SSE buffering & timeouts | Sends `Cache-Control: no-cache, no-store, no-transform`, `Connection: keep-alive`, `X-Accel-Buffering: no`, and `: keep-alive\n\n` every `15s`; `120s` turn deadline + `15s` cleanup reserve fit within Fluid Compute `300s` default. |
| Stateless MCP & auth | `stateless=True`, `json_response=True`, zero in-memory session storage; bearer tokens stored only as SHA-256 hashes in PostgreSQL; approval vault uses stateless Fernet (`AGENT_APPROVAL_KEY`). |
| Polling load | `useOrderPolling` pauses when tab is hidden (`visibilitychange`), stops immediately on terminal (`DELIVERED`/`CANCELLED`) and fatal (`401`/`404`), and backs off on errors. |
| Error sanitization | Production JSON errors strip tracebacks, DB URLs, raw tokens, confirmation IDs, and approval tokens; `X-Request-ID` preserved on every response including `500`. |

---

## 22. Ordered Production Deployment Runbook (Owner-Authorized Only — Not Executed Yet)

> **Neon scope warning:** Always pass `--project-id cold-rice-29438774` and an explicit branch ID (`development`: `br-odd-morning-bizz7i5o`, `production`: `br-rough-fog-bi42g6xm`). Never rely on Neon's default branch (`production` is default). Never access unrelated Neon projects.

1. **Pre-flight backup:** Create Neon branch snapshots (or confirm PITR window) on **dev** (`br-odd-morning-bizz7i5o`) and **prod** (`br-rough-fog-bi42g6xm`) before migrating.
2. **Migrate Neon FIRST (forward-only, additive):** Use **direct (non-pooler)** connection strings in temporary process-scoped overrides — note that local `.env` currently holds a **pooled** (`-pooler`) URL, which must **not** be used for Alembic DDL/advisory locks. Run `alembic upgrade head` (`0002` → `0004_chat_request_idempotency`) and `alembic check` on **dev** first, then **prod** (use the `-pooler` URL strictly for Vercel runtime). Because `0003` and `0004` are purely additive and `066a5a7`'s `/ready` check validates connectivity, required table existence, and seed counts (`120/3,000/7/3,133`) rather than pinning `alembic_version == '0002_checkout_context'`, the live `066a5a7` backend remains compatible. Do not run automated tests against prod.
3. **Verify environment separation & set Production Backend env vars BEFORE merging:**
   - Preview isolation already applied on `twiggy-genie` (`prj_syZpg9Lhfzm83GWGq2ZqgbnqP5mH`): `DATABASE_URL` and `APP_ENV` were narrowed from `production,preview` to **`production`-only**, with separate `preview` vars targeting Neon `qa-preview` (`br-shy-cloud-biq6nsd0`). Never re-share `DATABASE_URL` across `production,preview`.
   - Before merging `main`, verify **Production** has: `APP_ENV=production`, `DATABASE_URL` (prod **`-pooler`** URL), `LLM_PROVIDER=gemini`, `GEMINI_API_KEY` (non-placeholder, Sensitive), valid Fernet `AGENT_APPROVAL_KEY` (Sensitive — never rotate mid-approval), non-empty non-wildcard `CORS_ALLOWED_ORIGINS`, `PUBLIC_BASE_URL=https://twiggy-genie-seven-delta.vercel.app`, `DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=2`, `DB_POOL_RECYCLE=180`, `DB_POOL_PRE_PING=true`, and `DB_CONNECT_TIMEOUT=10`. Missing/placeholder values fail `GET /ready` with HTTP `503 CONFIGURATION_INVALID` via `check_production_config_readiness()`.
4. **Merge release branch to `main`:** Open a PR or fast-forward merge verified `feature/genie-agent` into `main` (do **not** deploy from a dirty local tree or force-push). Vercel Git integration deploys Production automatically.
5. **Verify Backend Production deployment:** Confirm `GET /health` `200` (`environment: "production"`), `GET /ready` `200` (`database: "connected"`, `catalogue: "ready"`, `schema: "compatible"`, `configuration: "ready"`), unauth `POST /mcp` `401` (`WWW-Authenticate: Bearer`), `GET /mcp/` `404`, and `tools/list` returns all 8 exact typed schemas.
6. **Promote Frontend Vercel project (`twiggy-genie-web`, Option A):** Project `prj_ESILG9xk8q1sbu9LIOnHYxccaIFl` already exists. Set `Root Directory` to `frontend/`, link `MusthabaSM/twiggy-genie` (branch `main`), set **Production** `VITE_API_BASE_URL=https://twiggy-genie-seven-delta.vercel.app` (no trailing slash; build-time value — rebuild required after change), deploy Production, and confirm its public HTTPS origin (currently `https://twiggy-genie-web-snowy.vercel.app` unless a custom domain is attached). **Disable Vercel SSO Deployment Protection** on `twiggy-genie-web` Production (and confirm `twiggy-genie` Production stays publicly reachable) so organizers and external MCP clients do not hit a Vercel login wall.
7. **Update Backend Production `CORS_ALLOWED_ORIGINS` & redeploy:** Set `CORS_ALLOWED_ORIGINS` on Production to the exact frontend production origin (no wildcard, no trailing slash) and **redeploy Backend Production** so FastAPI CORS and MCP `transport_security()` reload the origin.
8. **Post-deploy smoke check:** Verify in an incognito browser: signup/login, SSE streaming without proxy buffering, direct hard refresh on `/orders` and `/profile`, cart mutation, preview, approval (including `> ₹2,000` second confirmation), simulated tracking, cancellation, and external `/mcp` client parity. Delete temporary Neon `qa-preview` branch (`br-shy-cloud-biq6nsd0`) and remove temporary automation bypass secrets once preview QA is finished.
9. **Rollback:** Instant Rollback in Vercel Deployments promotes previous healthy Frontend/Backend builds independently; `0004` stays backward-compatible with `066a5a7`.
