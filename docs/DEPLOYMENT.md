# Twiggy Genie — Vercel Deployment Guide

**Status:** Deployment preparation complete (Phase 2C — **not deployed yet**).  
**Last Verified:** 2026-12-24 (against official Vercel docs and local repository static checks).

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
| `AUTH_RATE_LIMIT_PER_MINUTE` | `60` | Preview & Prod | Per-instance limiter (`0` disables if needed during eval bursts). |
| `EVAL_TOKEN_RATE_LIMIT_PER_MINUTE` | `120` | Preview & Prod | Per-instance limiter; keep generous for automated evals. |
| `CONFIRMATION_TTL_MINUTES` | `10` | Phase 3+ | Preview confirmation lifetime. |
| `EXTRA_APPROVAL_THRESHOLD_INR` | `2000` | Phase 3+ | Extra approval required strictly above ₹2,000. |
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

## 8. Development Database Usage (Neon Dev Branch)

- Used for local development, integration tests (with `TWIGGY_REVIEW_TARGET=owner-confirmed-development`), and Vercel **Preview** deployments.
- Already migrated to **`0002_checkout_context` (head)** (upgraded from `0001_commerce` in Phase 3D) with **14 application tables**, **120 restaurants**, **3,000 dishes**, **7 allergens**, and **3,133 dish-allergen links**, plus expanded `orders` snapshot-immutability triggers.
- Runtime uses the Neon **pooled** (`-pooler`) connection string with `sslmode=require`.
- Migrations use the Neon **direct** (non-pooler) connection string temporarily in your local shell — never run migrations automatically inside Vercel requests.

---

## 9. Production Database Preparation (Neon Default Production Branch — Manual Only)

Do **not** run these until the owner confirms the exact intended production branch and explicitly authorizes production setup:

1. **Verify the existing Neon production branch:** The owner already has a **default Neon production branch** from which the development branch was created (a new production branch does not necessarily need to be created). Inspect branch name, database name, and existing table state before running any command — never assume it is empty or overwrite existing data.
2. In a local PowerShell session, point `DATABASE_URL` **temporarily** to the verified **direct** (non-pooler) production URL (never write it to Git or print it):
   ```powershell
   Set-Location backend
   $env:DATABASE_URL = "<paste-neon-prod-direct-url-locally>"
   try {
       .\.venv\Scripts\python.exe -B -m alembic upgrade head
       .\.venv\Scripts\python.exe -B -m alembic current   # expect: 0002_checkout_context (head)
       .\.venv\Scripts\python.exe -B -m alembic check     # expect: No new upgrade operations detected.
       .\.venv\Scripts\python.exe -B ..\scripts\seed_database.py
       .\.venv\Scripts\python.exe -B ..\scripts\seed_database.py  # idempotency check: 0 inserts
   } finally {
       Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
   }
   ```
3. Store the production **pooled** (`-pooler`) Neon URL in Vercel → **Production** `DATABASE_URL` only.
4. Verify post-deploy readiness via `GET https://<prod-domain>/ready` → expects HTTP `200` with `{"status":"ready","database":"connected","catalogue":"ready"}` (confirms DB connectivity + 4 required tables + exact `120 / 3000 / 7 / 3133` counts without running DDL/DML!).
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
| Order simulator | No persistent background worker daemon | Use deterministic timestamp-based progression from `placed_at` (already planned in ADR-008); add UI polling or SSE reconnect. |
| Rate limiting | In-memory limiter resets per instance/cold start | Acceptable for initial competition smoke test; consider DB-backed counters or Vercel Firewall/WAF if abuse arises. |
| Filesystem | Read-only except ephemeral `/tmp` | Never write persistent files, logs, or SQLite DBs to disk on Vercel. |
| Shutdown | 500 ms `SIGTERM` window | Keep lifespan cleanup minimal (`engine.dispose()` + manager exit). |
| Request concurrency | Synchronous SQLAlchemy blocks worker thread during DB I/O | Keep queries short/indexed and avoid holding DB sessions open across external LLM calls! |

---

## 17. Future Frontend Integration (Phase 5 — Single Public Submission Domain)

Once `frontend/` (React + TypeScript + Vite + Tailwind) is created, choose **one** routing model:

- **Option A (Recommended): Vercel Services (Beta) in root `vercel.json`**
  - Change Vercel project **Root Directory** to `.` (repository root).
  - Add root `vercel.json` using the **current `services` schema** (never legacy `experimentalServices`):
    ```json
    {
      "$schema": "https://openapi.vercel.sh/vercel.json",
      "services": {
        "frontend": { "root": "frontend/", "framework": "vite" },
        "backend": { "root": "backend/", "entrypoint": "app/main.py" }
      },
      "rewrites": [
        { "source": "/health", "destination": { "service": "backend" } },
        { "source": "/ready", "destination": { "service": "backend" } },
        { "source": "/mcp", "destination": { "service": "backend" } },
        { "source": "/api/:path*", "destination": { "service": "backend" } },
        { "source": "/(.*)", "destination": { "service": "frontend" } }
      ]
    }
    ```
  - Benefits: single public submission URL, shared `Host` header (clean `PUBLIC_BASE_URL` for `/mcp`), zero CORS complexity, atomic frontend+backend previews and rollbacks. *(Verify Services support for exact `/mcp` + SSE headers on a preview deployment before switching production!)*
- **Option B (Fallback): Two separate Vercel projects**
  - Backend rooted at `backend/`; Frontend rooted at `frontend/` with `frontend/vercel.json` rewriting `/api/:path*`, `/mcp`, `/health`, `/ready` to the backend URL.
  - Check carefully that external rewrites preserve `Authorization`, HTTP methods, SSE streaming, and forward a `Host` header matching `PUBLIC_BASE_URL` (avoiding `421`).

---

## 18. Availability Considerations Through 31 January 2027

The organizer requires the submitted URL to remain online through **31 January 2027** (~38 days from 24 Dec 2026):

- **Vercel plan limits:** Verify bandwidth, function invocation, Active CPU / Fluid Compute hours, and build minute quotas in your Vercel dashboard (free Hobby quotas are usage-capped and non-SLA).
- **Neon limits:** Verify storage, CU-hours, active compute hours, autosuspend wake latency, and project expiration rules on your Neon plan so the production database is not paused/exhausted during organizer hidden MCP grading.
- **Gemini API quota:** Monitor API quota and spend caps before running the 25–40 intent eval suite and leaving the live demo accessible through 31 Jan 2027.
- **Monitoring:** Periodically verify `/health` and `/ready` (and avoid deploying breaking edits after submission lock). Keep secrets rotatable without changing URLs.

---

## 19. Phase 5C / 5C.5 Streaming Chat Deployment Requirements (Not Yet Deployed)

Before deploying `POST /api/chat/stream` and `GET /api/chat/sessions*` to Vercel:
1. **Database migrations (`0003_agent_conversations` + `0004_chat_request_idempotency`):** Run `alembic upgrade head` (forward-only) on dev Neon (Preview) and prod Neon (Production) **only after** owner authorizes shared-database migrations. Both shared Neon branches currently remain at `0002_checkout_context`. Running only `0003` would break `client_request_id` idempotency requests because `0004_chat_request_idempotency` is required by `backend/app/api/chat.py`.
2. **Backend-only environment variables:** Set **`AGENT_APPROVAL_KEY`** (valid Fernet key, Sensitive — never `VITE_*`) and **`GEMINI_API_KEY`** (Sensitive — never `VITE_*`) on Preview and Production before enabling `/api/chat/stream`. Missing `AGENT_APPROVAL_KEY` returns HTTP `503 APPROVAL_VAULT_UNCONFIGURED` to authenticated callers without blocking `/health`, `/ready`, or `/mcp`.
3. **Optional quota overrides:** Defaults enforce `AGENT_RPM_LIMIT=12`, `AGENT_RPD_LIMIT=450` (Pacific `America/Los_Angeles` day key), `AGENT_USER_RPM_LIMIT=6`, `AGENT_TURN_DEADLINE_SECONDS=120`, and `AGENT_CLEANUP_RESERVE_SECONDS=15` (under Fluid Compute Hobby's `300s` default `maxDuration`).
4. **Proxy/SSE headers:** Endpoint sends `Cache-Control: no-cache, no-store, no-transform`, `X-Accel-Buffering: no`, UTF-8 (`ensure_ascii=False`), and `: keep-alive\n\n` every `15s`. Verify unbuffered streaming on a Vercel Preview deployment before switching Production.
