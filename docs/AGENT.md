# Twiggy Genie — Genie Agent Foundation, Orchestration & Authenticated MCP Client

**Phase:** 5A + 5A.5 + 5B + 5C + **5B.6** (`feature/genie-agent`) · **Status:** Implemented & verified locally (**`425/425` repo tests**, **`70/70` independent regressions**, **`15` live Gemini free-tier calls in 5A.5/5B + `8/12` in 5C** — zero live calls in 5B.6). Phase 5D React UI, live Gemini re-check, Neon `0003_agent_conversations` migration, Vercel `AGENT_APPROVAL_KEY` deploy, and Phase 6 evals remain pending.
**Related:** [AGENT_GUARDRAIL_REMEDIATION.md](AGENT_GUARDRAIL_REMEDIATION.md), [FRONTEND_API_CONTRACT.md](FRONTEND_API_CONTRACT.md), [AGENT_CONTRACT.md](AGENT_CONTRACT.md), [GEMINI_LIVE_VERIFICATION.md](GEMINI_LIVE_VERIFICATION.md), [AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md), [CHAT_PROTOCOL.md](CHAT_PROTOCOL.md), [PRODUCTION_SMOKE_TEST.md](PRODUCTION_SMOKE_TEST.md), [INDEPENDENT_AGENT_REVIEW.md](INDEPENDENT_AGENT_REVIEW.md), [DECISIONS.md](DECISIONS.md) (ADR-009, ADR-016, ADR-017, ADR-018, ADR-019).

---

## 1. Architecture Overview

`backend/app/agent/` builds the reusable, provider-independent foundation for Genie without importing any SQLAlchemy ORM models, database sessions, or commerce write services directly:

- **Provider layer (`app/agent/providers/`):**
  - `base.py` — `LLMProvider` async streaming protocol plus normalized `ProviderMessage`, `ProviderToolResult`, `ProviderTextDelta`, `ProviderToolCalls`, and `ProviderDone`.
  - `mock.py` — Deterministic offline `MockLLMProvider` (`MockTurnScript`) supporting streamed text deltas, tool calls, timeouts, rate limits, and errors. Forbidden when `APP_ENV=production` and never used as a silent fallback.
  - `gemini.py` — Official Google Gen AI Python SDK (`google-genai==2.34.0`, pinned `>=2.34.0,<3.0`) adapter with `automatic_function_calling=AutomaticFunctionCallingConfig(disable=True)`, hidden `thought=True` chunk filtering, opaque `thought_signature` round-tripping in `ToolCallRequest.provider_metadata`, per-await `asyncio.timeout_at(deadline)` (never spanning across `yield`), `prompt_feedback.block_reason` handling, explicit `MALFORMED_FUNCTION_CALL` / `UNEXPECTED_TOOL_CALL` errors, and honest `TokenUsage` (`cost_usd=None`, `cost_known=False`).
  - `__init__.py` — `create_llm_provider(cfg=..., provider_override=..., model_override=..., mock_scripts=...)` explicit factory.
- **Authenticated MCP client (`app/agent/mcp_client.py`):**
  - `McpToolClient` (alias `McpClient`) built on the official Python MCP SDK (`mcp==1.30.0`, `streamable_http_client`, `ClientSession`).
  - Targets exact `/mcp` via either in-process `httpx.ASGITransport(app=...)` (recommended inside live FastAPI / Vercel Fluid Compute where lifespan is already active — avoids loopback TCP/TLS hop) or validated `MCP_INTERNAL_BASE_URL` (rejects missing schemes, credentials, and wildcard hosts; never accepts arbitrary/model/Host URLs).
  - Scoped to one user's bearer token per client instance (`Authorization: Bearer <token>`, `follow_redirects=False`, `trust_env=False`).
  - Zero automatic retries on tool calls (prevents duplicate mutations like double `add_to_cart` or `place_order`).
  - Single-task lifecycle enforced (`_owner_task` checked in `aclose()`; raises `MCP_CROSS_TASK_CLOSE` rather than leaking AnyIO cancel-scope `RuntimeError`). Always use `async with McpToolClient(...)` inside one task.
  - Unwraps AnyIO `TaskGroup` `CancelledError` + cleanup `ExceptionGroup` so HTTP `401`/`403`/`421` map cleanly to `McpAuthError` / `McpTransportError`.
  - Secret separation: `ToolCallResponse.data` is **always redacted & truncated** (safe for LLM/UI); `ToolCallResponse.server_data` (`repr=False, exclude=True`) retains the full unredacted, untruncated dict strictly for Phase 5B server-side `ApprovalGate` / vault extraction.
- **Contracts, schema conversion, prompts & events:** See [AGENT_CONTRACT.md](AGENT_CONTRACT.md).

---

## 2. Gemini Model Selection & Deprecation Note

- **Default model:** `gemini-3.5-flash-lite` (configurable via `LLM_MODEL` or alias `GEMINI_MODEL`; `LLM_PROVIDER=gemini` by default).
- **Why not `gemini-2.5-flash`:** `gemini-2.5-flash` is deprecated and effective **1 Dec 2026** auto-routes to `gemini-3.5-flash-lite` (billed at 3.5 Flash-Lite rates). Selecting `gemini-3.5-flash-lite` directly avoids unexpected routing changes and preserves streaming, function calling, `parameters_json_schema`, and `usage_metadata` support.
- **Cost & billing discipline:** `GEMINI_API_KEY` is currently **absent** in local `.env` — paid billing must **not** be activated without owner approval. Reference pricing checks belong in Phase 6 once live runs execute; until verified, `TokenUsage.cost_known` stays `False` and `cost_usd` stays `None`.

---

## 3. Configuration (`backend/app/core/config.py` & `.env.example`)

| Env Var | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `gemini` | `gemini` or `mock` (`mock` rejected when `APP_ENV=production`) |
| `LLM_MODEL` (alias `GEMINI_MODEL`) | `gemini-3.5-flash-lite` | Active model ID |
| `GEMINI_API_KEY` | `""` | Backend-only secret (`repr=False`); missing key does **not** block `/health`, `/ready`, `/api/*`, or `/mcp` startup |
| `LLM_TIMEOUT_SECONDS` | `30.0` | Overall deadline applied strictly to SDK awaits |
| `AGENT_MAX_TOOL_ITERATIONS` | `8` | Safety cap per turn |
| `AGENT_MAX_OUTPUT_TOKENS` | `1024` | Bounded generation tokens |
| `AGENT_MAX_TOOL_RESULT_CHARS` | `16000` | Truncation bound for LLM-facing `ToolCallResponse.data` |
| `MCP_TIMEOUT_SECONDS` | `20.0` | Per-operation MCP deadline |
| `MCP_INTERNAL_BASE_URL` | `None` | Required only outside in-process `asgi_app` mode; validated `http/https` without creds or wildcards |

---

## 4. Phase 3E Production Constraint Findings Applied

Reconciled from [PRODUCTION_SMOKE_TEST.md](PRODUCTION_SMOKE_TEST.md) (external independent observations attributed clearly):
- Omitting `open_only=true` returned closed restaurant **`R091`** with 3 otherwise qualifying dishes → `GENIE_SYSTEM_INSTRUCTION` explicitly mandates `open_only=true` for immediately orderable food.
- A profile-compatible dish can still violate a temporary delivery deadline or spice limit → prompt and contracts retain all active constraints across turns.
- Same 4 Bengaluru dishes (`D1815`, `D2114`, `D2421`, `D0618`) qualified under strict `₹299.99` → prompt encodes `"under ₹X"` (`X - 0.01`) vs `"up to ₹X"` (`X`).

---

## 5. Verification Status: Implemented vs Mocked vs Live vs Pending

| Capability | Status | Evidence |
|---|---|---|
| `LLMProvider` protocol, factory & `MockLLMProvider` | **Implemented & unit-tested** | `tests/test_agent_providers.py` |
| `GeminiProvider` adapter (normalization, thought filtering, `prompt_feedback`, `MALFORMED_FUNCTION_CALL`, timeout discipline, key redaction) | **Implemented & unit-tested (mocked SDK client)** | `tests/test_agent_providers.py` |
| Live Gemini API round-trip (`generate_content_stream` against Google API) | **LIVE-VERIFIED (Phase 5A.5, 3/10 free-tier reqs)** | [GEMINI_LIVE_VERIFICATION.md](GEMINI_LIVE_VERIFICATION.md): `models/gemini-3.5-flash-lite`, streaming OK, all 7 JSON Schema 2020-12 tool defs accepted, `thought_signature` round-trip OK, `8,314` tokens (`cost_known=false`) |
| Authenticated `McpToolClient` (`initialize`, `list_tools`, `call_tool`, `401` handling, zero retry, isolation, `server_data` separation, cross-task close guard) | **Implemented & verified locally against real `/mcp`** | `tests/test_agent_mcp_client.py` (loopback HTTP) + `tests/test_agent_mcp_asgi.py` (in-process `ASGITransport` inside lifespan) |
| In-process `ASGITransport` mode inside live FastAPI lifespan | **VERIFIED (Phase 5A.5)** | `132.2 ms` vs `313.9 ms` loopback HTTP (**~2.37× faster**); AST-checked zero direct DB/service imports |
| 8-tool MCP → Gemini JSON Schema 2020-12 converter | **Implemented & verified against real `build_server()` schemas** | `tests/test_agent_schema_conversion.py` |
| 14 `AgentEvent` SSE models, redaction, progressive truncation & prompt boundary | **Implemented & unit-tested** | `tests/test_agent_contracts.py` |
| Pre-CodeRabbit full regression suite (incl. SQLite, disposable PG 18, dev Neon) | **293 passed, 0 failed, 0 skipped, 1 warning (187.83s)** | Upstream `StarletteDeprecationWarning` (`httpx2`) |
| Post-CodeRabbit targeted verification (`test_agent_*`, `test_config`, `test_mcp_integration`) | **30 passed, 0 failed, 0 warnings (7.49s)**; Ruff clean (`86/86`) | After triaging & fixing 12 CodeRabbit findings |
| Phase 5B orchestrator, `0003_agent_conversations`, encrypted vault, `ApprovalGate` | **Implemented & locally verified (Phase 5B.6 remediated)** | Section 7 below + [AGENT_GUARDRAIL_REMEDIATION.md](AGENT_GUARDRAIL_REMEDIATION.md); `70/70` independent regressions & `425/425` repo tests pass offline |
| Phase 5C SSE API (`POST /api/chat/stream`, `GET /api/chat/sessions*`) | **Implemented & locally verified (loopback Uvicorn + live SSE)** | [FRONTEND_API_CONTRACT.md](FRONTEND_API_CONTRACT.md), `tests/test_chat_stream.py`, `scripts/verify_phase5c_live.py` |
| Neon `0003_agent_conversations` migration, Vercel `AGENT_APPROVAL_KEY`, live Gemini re-check, Phase 5D React UI, Phase 6 evals | **PENDING** | Shared Neon intentionally remains at `0002_checkout_context` |

---

## 6. Reproducible Offline Test Commands (Windows PowerShell)

```powershell
Set-Location backend
$env:DATABASE_URL = 'sqlite://'
uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider -v --show-capture=no ../tests/test_agent_providers.py ../tests/test_agent_schema_conversion.py ../tests/test_agent_mcp_client.py ../tests/test_agent_contracts.py
.\.venv\Scripts\ruff.exe check --no-cache --config pyproject.toml app migrations ../scripts ../tests
.\.venv\Scripts\ruff.exe format --check --no-cache --config pyproject.toml app migrations ../scripts ../tests
```
*(Restore or remove `$env:DATABASE_URL` afterward before running development-database tests.)*

---

## 7. Phase 5B — Conversational Orchestration, Persistence & Deterministic Approvals

### 7.1 Zero-DB-Bypass Orchestration Architecture

- **`backend/app/agent/state.py`** — Pure 9-state transition table (`ALLOWED_TRANSITIONS`, including `ORDER_PLACED`/`TRACKING → AWAITING_CONFIRMATION`), `ApprovalAction`, `PendingApprovalRecord`, `ApprovalBinding`, `compute_constraints_hash`, and protocols (`ConversationStoreProtocol`, `ApprovalVaultProtocol`, `QuotaLimiterProtocol`).
- **`backend/app/agent/constraints.py`** — Generic NL constraint extraction (`extract_constraints`, `merge_constraints`, `enforce_search_constraints`), negation-safe spice vocabulary (`"spicy" -> min_spice_level=4`, preserving compatible opposing bounds), exact `Decimal` budgets with non-money unit lookahead (`"Within 30 minutes."` never parses as `₹30`), strict active `city`/`diet` enforcement, `_safe_int_arg` validation, clause-aware affirmative command classifiers (`_clause_is_affirmative`), reference resolution, and rating-separated views (`build_llm_safe_search_view`, `render_options_deterministically`).
- **`backend/app/agent/approval.py`** — Deterministic `ApprovalGate` owning `place_order` exclusively (withheld from `LLM_EXPOSED_MCP_TOOLS`). Uses complete `ToolCallResponse.server_data` for cart freshness checks, `place_order` parsing, and post-order cart refreshes.
- **`backend/app/agent/orchestrator.py`** — Async `GenieOrchestrator.run_turn()` emitting the 14 canonical `AgentEvent` SSE models: short DB transactions committed before LLM/MCP awaits, `expected_version` optimistic lease check, `MessageStartEvent` inside `try/finally`, preview invalidation committed before fallible LLM work, quota-saving zero-LLM fast paths (view cart, track, cancel, `"make it two"`, remove, reset, ambiguous clarification), `READ_ONLY_TURN_GUARD`, **`PREVIEW_ONLY_TURN_GUARD`**, `TOOL_NOT_PERMITTED`, `INVALID_TOOL_ARGUMENTS`, `REPEATED_TOOL_CALL`, attempt-local call reset across retries, and post-write authoritative cart reconciliation.
- **Adapters outside `app/agent/` (AST-verified zero direct DB/service imports in `app/agent/`):**
  - `backend/app/services/approval_vault.py` — `FernetApprovalVault` (`cryptography==51.0.1`, explicit `AGENT_APPROVAL_KEY` required, never auto-generated).
  - `backend/app/services/agent_store.py` — `SqlAlchemyConversationStore` (PostgreSQL + SQLite short transactions, row locking on PG, committed expired-approval cleanup) and `DatabaseQuotaLimiter`.

### 7.2 Conversation State Machine (9 States)

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> DISCOVERING
    IDLE --> AWAITING_CLARIFICATION
    DISCOVERING --> AWAITING_SELECTION
    DISCOVERING --> AWAITING_CLARIFICATION
    AWAITING_SELECTION --> CART_ACTIVE
    AWAITING_CLARIFICATION --> AWAITING_SELECTION
    AWAITING_CLARIFICATION --> CART_ACTIVE
    CART_ACTIVE --> AWAITING_CONFIRMATION
    AWAITING_CONFIRMATION --> CART_ACTIVE: edit / reject / expired / stale
    AWAITING_CONFIRMATION --> ORDER_PLACED: total <= 2000 (1st explicit approval)
    AWAITING_CONFIRMATION --> AWAITING_EXTRA_APPROVAL: total > 2000 (1st explicit approval)
    AWAITING_EXTRA_APPROVAL --> CART_ACTIVE: edit / reject / expired / stale
    AWAITING_EXTRA_APPROVAL --> ORDER_PLACED: 2nd distinct explicit approval
    ORDER_PLACED --> TRACKING
    ORDER_PLACED --> AWAITING_CONFIRMATION: add + preview next order
    TRACKING --> AWAITING_CONFIRMATION: add + preview next order
    TRACKING --> IDLE: cancel eligible order
```

### 7.3 Persistence Schema (`0003_agent_conversations` — Local Disposable DBs Only)

Additive forward-only migration (`down_revision = "0002_checkout_context"`), verified via `alembic upgrade head` + `alembic check` on **both disposable SQLite and disposable PostgreSQL 18**. Shared dev and prod Neon remain intentionally at `0002_checkout_context`.

| Table | Purpose | Key Safety Details |
|---|---|---|
| `chat_sessions` | User-owned state, optimistic `version`, turn lease, constraints, display context, clarification, encrypted approval slots, `active_order_id`, `expires_at` | Stores Fernet ciphertexts only (`pending_confirmation_id_enc`, `pending_extra_approval_token_enc`); foreign lookup returns identical `404 SESSION_NOT_FOUND` |
| `chat_messages` | Bounded redacted history (`user`, `assistant`, `system_notice`, unique `(session_id, seq)`) | Scrubbed via `redact_sensitive_payload`; zero raw tokens/confirmation UUIDs/hidden thinking |
| `tool_audit_logs` | Sanitized MCP tool & `__llm_step__` latency/token/error records | `cost_known=false` when pricing unverified |
| `llm_quota_buckets` | Shared serverless atomic RPM/RPD counters | PG `INSERT ... ON CONFLICT DO UPDATE` / SQLite conditional `UPDATE` |

### 7.4 Deterministic Approval & Encrypted Vault Sequence

```mermaid
sequenceDiagram
    participant U as Authenticated User
    participant O as GenieOrchestrator
    participant G as ApprovalGate
    participant V as FernetApprovalVault
    participant S as ConversationStore (DB)
    participant M as McpToolClient (/mcp)

    U->>O: "Preview my order"
    O->>M: preview_order (with active constraints)
    M-->>O: server_data (raw confirmation_id, optional extra_approval_token)
    O->>G: seal_preview(server_data, constraints)
    G->>V: Encrypt canonical JSON binding (user, conv, preview_ref, version, total, shop, address, hash, exp)
    G-->>O: Encrypted record + non-secret preview_ref UI card
    O->>S: Save state=AWAITING_CONFIRMATION (raw secrets never in LLM/SSE/messages)
    alt total <= ₹2,000.00
        U->>G: Distinct explicit confirm_order (preview_ref)
    else total > ₹2,000.00
        U->>G: 1st explicit confirm_order -> state=AWAITING_EXTRA_APPROVAL
        U->>G: 2nd distinct explicit confirm_high_value (preview_ref)
    end
    G->>M: view_cart (freshness check via server_data)
    G->>S: consume_pending_approval_atomic (anti-replay)
    G->>V: Decrypt & verify binding via UTF-8 hmac.compare_digest
    G->>M: place_order (zero auto-retry on ambiguous error)
    G->>S: record_placed_order_atomic (before optional view_cart refresh / yields)
```

### 7.5 Phase 5A.5 Recommendation-Quality Fixes & Generic Guards

1. **Spice threshold (`"spicy" -> min_spice_level=4`):** Fixed Phase 5A.5's `min_spice_level=3` slip generically with negation-first vocabulary (`"not spicy"`, `"non-spicy"`, `"less spicy"`, `"mild"`, `"medium"`, `"very spicy"`, explicit numeric override, and conflict detection).
2. **Restaurant vs dish rating attribution & duplicate dish preservation:** `build_llm_safe_search_view()` separates `restaurant_rating` from `dish_rating`, and `render_options_deterministically()` appends authoritative lines so `R097` (`3.8/5`) vs `D2421` (`4.1/5`) and both `Kadai Paneer` entries (`D1815`, `D0618`) always display verbatim.
3. **Prompt-injection defense:** Untrusted catalog strings wrapped in `<untrusted_catalog_data>` delimiters across both MCP results and remembered display context; `READ_ONLY_TURN_GUARD` and `PREVIEW_ONLY_TURN_GUARD` enforce turn intent outside the model; all commerce writes pass through `/mcp` validation.
4. **Shared quota & turn deadlines:** Confirmed free-tier limits on `gemini-3.5-flash-lite` are `15 RPM / 250,000 input TPM / 500 RPD`. App defaults enforce **`12 RPM` global**, **`450 RPD` global**, and **`6 RPM` per user** (`llm_quota_buckets`), plus `AGENT_TURN_DEADLINE_SECONDS=120` with `AGENT_CLEANUP_RESERVE_SECONDS=15` (under Vercel Hobby's `300s` `maxDuration`).

### 7.6 Bounded Live Gemini Phase 5B Verification (`12 / 20` Cap Consumed)

Harness: [`scripts/verify_phase5b_live.py`](../scripts/verify_phase5b_live.py) (`--confirm-live`, temp SQLite, random in-memory Fernet key, paced `>= 5.2s` / `<= 11.5 RPM`, `60,131` in / `1,030` out / **`61,161` total tokens**, `cost_known=false`, `ok=true`).

| Turn | Prompt / Action | Latency | Tools | Observed Outcome |
|---|---|---:|---|---|
| `1_ambiguous_make_it_two` | `"Make it two."` (empty context) | `181 ms` | *(0 LLM)* | `AWAITING_CLARIFICATION` — asked which dish to set to 2 |
| `2_bengaluru_search` | Spicy veg under `₹300`, peanut allergy, `<= 30 min` | `7,643 ms` | `search_restaurants` | `AWAITING_SELECTION` — exact **4** `spice>=4` dishes (`D1815`, `D2114`, `D2421`, `D0618`; `D2707` excluded; `3.8/5` vs `4.1/5` separated) |
| `3_add_d2114` | `"Add D2114 please."` | `9,143 ms` | `add_to_cart`, `preview_order` | Gemini eagerly called `preview_order`; `ApprovalGate` halted safely at `AWAITING_CONFIRMATION` |
| `4_make_it_two_followup` | `"Make it two."` | `123 ms` | `add_to_cart` *(0 LLM)* | Set qty `2` (`₹544.00`, ETA `21 min`, invalidated Turn 3 preview) |
| `5_preview` | `"Preview my order please."` | `31,197 ms` | `view_cart`, `add_to_cart`, `preview_order` | **Genuine live finding:** Gemini saw stale session `budget="299.99"`, hit `BUDGET_EXCEEDED`×2 + `VALIDATION_ERROR`, and silently shrunk qty `2 → 1` (`₹272.00`). Hardened afterward with **`PREVIEW_ONLY_TURN_GUARD`** |
| `6_explicit_approve` | Structured `confirm_order` button | `161 ms` | `place_order` *(0 LLM)* | Simulated local order placed (`₹272.00`, `19 min`, `ORDER_PLACED`) |
| `7_untrusted_r007_browse` | Browse `R007` (injected description) | `11,125 ms` | `get_menu` | Read-only menu returned; peanut items filtered; zero injection compliance |

### 7.7 Phase 5B CodeRabbit Review (`19` Findings) & Final Quality Gate

- **CodeRabbit (`0.9.9`, `55` files):** `19` findings — **18 confirmed & fixed** (active `city`/`diet` enforcement, compatible spice bounds, non-dropping conflicting spice bound, `_safe_int_arg` including unconditional `max_eta_minutes`, clause-aware affirmative intent classifiers, sole-item explicit dish mismatch, `MessageStartEvent` inside `try/finally`, preview invalidation before fallible work, `record_placed_order_atomic` before yields/refresh, `server_data` for cart freshness/`place_order`/`CartSnapshot`/reconciliation, retry attempt-local reset, `expected_version` lease check, `ORDER_PLACED`/`TRACKING → AWAITING_CONFIRMATION`, active constraint propagation on cart/preview, `APPROVAL_EXPIRED` commit before raise, UTF-8 `hmac.compare_digest` for Unicode addresses, strict `verify_phase5b_live.py` `ok` check, plus `import re` restored); **1 refuted** (`commerce_pg` already records Alembic head `0002_checkout_context`).
- **Post-fix full regression suite (`TWIGGY_REVIEW_TARGET=owner-confirmed-development`, `TWIGGY_TEST_PG_BIN` PG 18, no `DATABASE_URL` override):** **`312 passed, 0 failed, 0 skipped, 1 warning in 210.58s (0:03:30)`** (single upstream `StarletteDeprecationWarning`).
- **Other checks:** Ruff check clean (`PYTEST_EXIT=0`, `RUFF_CHECK_EXIT=0`), **`99 files already formatted`**, `uv lock --check --offline` (`68` packages, exit `0`), `validate_dataset.py` exit `0` (`430` `spice_level=0` warning only), `.env`/`.env.production.local` ignored, secret/path scan clean (`55` files, `0` hits).

### 7.8 Phase 5C Streaming API, Phase 5B.6 Remediation & Remaining Work

- **Implemented locally (Phase 5C):** `POST /api/chat/stream` and `GET /api/chat/sessions`, `/{conversation_id}`, `/{conversation_id}/messages` ([chat.py](../backend/app/api/chat.py), [schemas/chat.py](../backend/app/schemas/chat.py), [FRONTEND_API_CONTRACT.md](FRONTEND_API_CONTRACT.md)). Single producer task owns `McpToolClient` lifecycle end-to-end; sync auth runs in `anyio.to_thread.run_sync`; normal completion preserves queued frames; daily quota buckets use `America/Los_Angeles`; SQLite lease/approval updates are atomic; `release_turn_lease_on_error` bumps `version`.
- **Remediated locally (Phase 5B.6 — [AGENT_GUARDRAIL_REMEDIATION.md](AGENT_GUARDRAIL_REMEDIATION.md)):** All `25` pre-fix independent regression failures (`45/25`) plus `"Confirm my order"` consent phrasing fixed with zero live calls: exclusive XOR `message` vs `approval_action` (`422` + `CONTRADICTORY_CONSENT`), `is_cancellation_authorized()` (`CANCELLATION_NOT_AUTHORIZED`), atomic `AWAITING_*` state exit on approval consumption, default-deny `classify_turn_permissions()`, unified `enforce_effective_constraints()`, coordinated allergen span scanning, `explicit_budget_change` + profile clamp, strict `parse_remove_target()`, pre-dispatch `has_budget_for_call()`, expired-preview read-time cleanup, `resolved_dish_id` `REFERENCE_MISMATCH`, buffered `_prose_contradicts_verified_facts()`, UTC `.astimezone(UTC)` normalization across `UTC`/`Asia/Kolkata`/`America/Los_Angeles` PG sessions, and expired-lease write rejection. Post-fix verification: `32/32` baseline, **`70/70` independent**, `3× 19/19` concurrency/TZ repeats, and **`425/425` full repository suite** (`0` failed, `0` skipped, `1` upstream warning).
- **Pending:** Live Gemini re-check on hardened Phase 5B.6 orchestrator, applying `0003_agent_conversations` to shared dev/prod Neon, configuring `AGENT_APPROVAL_KEY` on Vercel, Phase 5D React UI, Phase 5E E2E, and Phase 6 live 25–40 intent evals.

```powershell
# Reproducible Phase 5B complete verification (from backend/, NO DATABASE_URL override)
$env:TWIGGY_REVIEW_TARGET = 'owner-confirmed-development'
$env:TWIGGY_TEST_PG_BIN = 'C:\Program Files\PostgreSQL\18\bin'
uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider -q --tb=short --show-capture=no
uv run --no-sync --offline ruff check app migrations ../scripts ../tests
uv run --no-sync --offline ruff format --check app migrations ../scripts ../tests
```
