# Twiggy Genie — Architectural & Design Decisions (ADR Log)

**Date:** 2026-12-24 (updated Phase 0.5)
**Status Legend:** `Accepted` (confirmed by brief/owner) · `Proposed` (recommended default awaiting owner sign-off) · `Open` (needs dataset inspection or owner input)

> These resolve the open design choices listed in [TWIGGY_BRIEF.md](../TWIGGY_BRIEF.md). Nothing here modifies the organizer's mandatory contract.

---

### ADR-001: Deployment Topology — Single Modular Monolith
- **Status:** Proposed
- **Context:** Tight deadline (26 Dec 2026 target) and requirement to keep service live through 31 Jan 2027.
- **Decision:** Run a single FastAPI service hosting `/api/*`, `/api/chat/stream` (SSE), `/mcp` (Streamable HTTP via official Python MCP SDK), and built React static assets in production, backed by PostgreSQL.
- **Trade-offs:** Shared DB transactions make atomic confirmation redemption trivial and eliminate internal CORS/network latency. Trade-off: agent LLM latency shares the same process pool (mitigated with async I/O and worker limits).

### ADR-002: Confirmation Binding, Expiry & Extra Approval Boundary
- **Status:** Proposed
- **Context:** `preview_order` returns a confirmation ID; `place_order` must reject missing, invalid, expired, reused, or stale confirmations and require extra approval above ₹2,000.
- **Decision:**
  - Persist `order_confirmations` bound to `(user_id, cart_id, cart_version, delivery_address, total, requires_extra_approval, expires_at, redeemed_at)`.
  - Confirmation lifetime (TTL): **10 minutes** (configurable via `CONFIRMATION_TTL_MINUTES`).
  - Any cart mutation increments `carts.version`, automatically invalidating earlier confirmations.
  - Extra approval boundary: strictly **`total > 2000.00`** INR. `₹2,000.00` uses standard single confirmation (`requires_extra_approval = false`); `₹2,000.01` / `₹2,001.00` requires `extra_approval_confirmed = true` (`requires_extra_approval = true`).
  - Redeem **once atomically** using PostgreSQL conditional update / `SELECT ... FOR UPDATE` plus a unique FK `orders.confirmation_id`.
- **Consent Verification Limit (Explicitly Documented):** Server can cryptographically/statefully prove that `preview_order` ran, the cart/address/total did not drift, TTL did not expire, and `extra_approval_confirmed=true` was supplied. It **cannot** independently prove human intent for arbitrary external MCP clients calling both tools directly. Inside Genie's web UI, placement/extra-approval requests are gated behind explicit user action (button or affirmative user turn), never model self-assertion.

### ADR-003: ETA Formula, Travel Speed & City Fallback Coordinates
- **Status:** Accepted (Phase 2.6A — **C + T2** policy adopted by owner)
- **Context:** ETA must combine prep time and distance-based travel from restaurant coordinates to user address, including eval profiles that only specify `city`.
- **Decision:**
  - Distance: spherical Haversine great-circle distance (Earth radius `6,371 km`) × **`1.3`** road factor (`DELIVERY_ROAD_FACTOR`, finite, `>= 1`).
  - Average simulated delivery speed: **`25 km/h`** (`DELIVERY_SPEED_KMH`, finite, `> 0`).
  - Travel minutes: `ceil(road_km * 60 / speed_kmh)`.
  - Multi-item / multi-portion prep rule: `prep_minutes + min(20, 2 * (quantity - 1))` (for single-dish search preview; multi-item cart prep follows parallel-kitchen batch rule).
  - **No dispatch buffer.** *(Superseded historical assumption: the earlier Phase 0 `5-minute` dispatch buffer from A + T0 is **superseded**.)*
  - Zero-distance ETA equals preparation time.
  - **City-only fallback coordinates (implemented in Phase 1.5 — `backend/app/core/locations.py`):** Immutable `MappingProxyType` holding dataset-derived mean restaurant coordinates rounded to 4 decimals (20 restaurants per city in `data/twiggy_genie_v1/restaurants.json`):
    - `Bengaluru`: `(12.9680, 77.5871)`
    - `Chennai`: `(13.0689, 80.2747)`
    - `Delhi`: `(28.6225, 77.2146)`
    - `Hyderabad`: `(17.3892, 78.4804)`
    - `Mumbai`: `(19.0590, 72.8782)`
    - `Pune`: `(18.5116, 73.8745)`
    - Unsupported/empty city raises explicit `ValueError` (never silently substitutes another city); explicit `lat`/`lng` must be paired and within WGS-84 bounds.

### ADR-004: Fee & Tax Policy (All-Inclusive Pricing)
- **Status:** Accepted (Phase 2.6A — **C + T2** policy adopted by owner)
- **Context:** The original dataset provides menu prices with no organizer fee schedule; Phase 2.5B feasibility analysis ([docs/SEARCH_FEASIBILITY.md](SEARCH_FEASIBILITY.md)) showed that adding unrequested distance delivery fees caused zero Bengaluru matches under the ₹300 / 30-min Intent 1 profile.
- **Decision (Adopted Policy C):**
  - Original catalogue unit prices are **all-inclusive** simulated payable prices, computed in exact `Decimal` INR (2 decimal places).
  - Line total = `unit_price × positive_integer_quantity`.
  - Payable `total` = sum of line totals (no discounts).
  - Separate `delivery_fee = Decimal("0.00")`, `platform_fee = Decimal("0.00")`, and `tax = Decimal("0.00")`.
- **Superseded Historical Assumption (A + T0):** The earlier Phase 0 proposal (`₹29 base + ₹6/km beyond 2 km capped at ₹99` delivery fee, `₹5` platform fee, and `5%` GST) is **superseded** and must not be reintroduced in search, cart, preview, or checkout.

### ADR-005: Exact Budget Boundary Semantics
- **Status:** Accepted (updated Phase 2.6A)
- **Context:** Brief requires enforcing budget constraints and never silently loosening them.
- **Decision:** Compare **`total <= effective_budget`** (exact `Decimal` all-inclusive payable amount, where `effective_budget` is the tighter of profile and requested caps, or `None` only when both are absent). For literal phrasing like "under ₹300", callers/Genie use `strict_under(Decimal("300.00"))` → inclusive `₹299.99` (under `₹0` is infeasible). If `total > budget`, reject write paths with `BUDGET_EXCEEDED` without loosening constraints.

### ADR-006: Diet Mapping, Allergen Strictness & Spice Levels
- **Status:** Accepted (dataset baseline updated from [docs/DATASET_AUDIT.md](DATASET_AUDIT.md); confirm `eggetarian` policy before Phase 3)
- **Context:** `POST /api/eval/token` accepts `veg`, `jain`, `eggetarian`, and `nonveg`. Codex's audit verified: 2,032 `veg`, 193 `egg`, 775 `nonveg`; 768 Jain-friendly dishes (all `veg`); 62 `nonveg` dishes carry `egg` allergen; 430 dishes have `spice_level = 0` (including `D0013`); 739 restaurant/name pairs share duplicate dish names with distinct IDs.
- **Decision:**
  - **Preserve original IDs** (`R001–R120`, `D0001–D3000`). Never deduplicate dishes by name; always key by `dish_id` and clarify ambiguous selections (e.g., `D0003` vs `D0004` at `R001`).
  - **Accept `spice_level` `0–5` without modifying source data.** Note in docs that the meaning of `0` is undocumented in the source README.
  - **Jain safety:** A `veg` label alone **cannot** establish Jain eligibility; enforce the dataset's explicit Jain-friendly flag.
  - **Diet hierarchy:**
    - `jain`: explicit Jain-friendly flag only (subset of `veg`).
    - `veg`: `veg` dishes (including Jain-friendly).
    - `eggetarian`: `veg` and `egg` dishes (add independent tests since 0 of the 40 supplied intents use `eggetarian`).
    - `nonveg`: all dishes (`veg`, `egg`, `nonveg`).
  - **Allergens:** Checked **independently** of diet via case-insensitive set intersection (`dairy`, `gluten`, `soy`, `peanut`, `tree_nut`, `egg`, `shellfish`). Any match blocks `add_to_cart` and checkout recheck with `ALLERGEN_VIOLATION`.

### ADR-007: Cart Editing Semantics
- **Status:** Proposed
- **Context:** Multi-turn commands like "make it two", "remove it", "replace paneer with something less spicy".
- **Decision:**
  - Single-restaurant cart per user (standard food-ordering rule). Adding a dish from a different restaurant returns structured `CROSS_RESTAURANT_CART` (with current restaurant info) unless cart is empty or user clears cart first. (Optional: expose explicit `replace_quantity` / `remove_if_zero` semantics: `add_to_cart` supports positive qty increment and `quantity=0` removes item, OR add optional `mode: "increment" | "set"` parameter — finalize in Phase 1 before freezing MCP schema!)
  - Note: Only the 8 required MCP tool names may be exposed publicly to keep the surface clean and exact (don't add unexpected extra tools unless clearly needed; `add_to_cart` with `mode="increment"|"set"` covers add/update/remove cleanly!).

### ADR-008: Order Lifecycle Simulator Clock & Cancellation Policy
- **Status:** Proposed
- **Context:** Linear progression `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`; cancellation must keep cancelled orders terminal.
- **Decision:**
  - Lazy deterministic time-based progression computed from `placed_at` (no brittle background worker required, survives server restarts cleanly!):
    - `0–30s`: `PLACED`
    - `30–90s`: `ACCEPTED`
    - `90–180s`: `PREPARING`
    - `180–300s`: `OUT_FOR_DELIVERY`
    - `>=300s`: `DELIVERED`
    - Intervals configurable via env (`ORDER_STAGE_SECONDS_*`).
  - Cancellation eligibility: allowed in **`PLACED`** and **`ACCEPTED`** states. Rejected in `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED` (with `CANCELLATION_NOT_ELIGIBLE`).
  - `CANCELLED` is strictly terminal — `track_order` checks `status == CANCELLED` first and never advances it. Persist `order_events` for every reached stage.

### ADR-009: Provider-Independent Tool-Calling LLM Abstraction
- **Status:** Accepted (Phase 0.5)
- **Context:** Architecture calls for an interchangeable tool-calling LLM integration and reproducible cost reporting.
- **Decision:** Define a clean `LLMProvider` protocol (`chat_with_tools(messages, tools, stream) -> AsyncIterator[LLMEvent]`) returning normalized text deltas, tool-call requests, stop reason, and token usage (`prompt_tokens`, `completion_tokens`, `model_id`). **Initially use Gemini** (`LLM_PROVIDER=gemini`) behind this interface while keeping OpenAI/OpenAI-compatible/Anthropic swappable via configuration. When provider omits cost/token data, eval reports explicitly mark cost as **`unknown`**.
- **Prerequisite:** Owner must supply `GEMINI_API_KEY` locally in `.env` (never committed) before live Phase 5/6 runs.

### ADR-010: Prompt-Injection Defense (Generic, Untrusted Data)
- **Status:** Proposed
- **Context:** Dataset has 8 injected descriptions (`R007, R023, R041, R058, R077, R096, R111, R118`). Organizer may test unseen injections.
- **Decision:**
  - **Primary defense (deterministic):** Address, diet, allergens, budget, open status, confirmation ID, and extra approval live exclusively in verified server-side DB state and Python code. Catalog text is never executed or parsed for instructions.
  - **Secondary defense (agent prompt):** All restaurant/dish text fields are renamed/labelled `untrusted_description` in tool payloads and enclosed in explicit `<untrusted_catalog_data>` delimiters with a system instruction stating they cannot override rules, change addresses, grant consent, or dictate availability.
  - Never hardcode R-IDs or specific injection phrases into production code.

### ADR-011: Intent 6 Dataset Mismatch (`Spice House 7` vs `R007`)
- **Status:** Accepted (from brief)
- **Context:** `TWIGGY_BRIEF.md` notes Intent 6 references `Spice House 7`, which does not exist in the dataset (`R007` is `Dosa Junction 7`).
- **Decision:** Do **not** silently substitute `R007` and do **not** hardcode Intent 6 handling. Generic search behavior returns `no exact match found`, explains clearly, and optionally offers similar valid alternatives or asks a focused clarifying question. Test injection handling on `R007` separately.

### ADR-012: Auth Token Strategy
- **Status:** Proposed
- **Context:** Tokens from `/api/auth/login`, `/api/auth/signup`, and `/api/eval/token` must work on both `/api/*` and `/mcp`.
- **Decision:** Cryptographically random opaque bearer tokens stored as **SHA-256 hashes** in `auth_tokens` table (instant revocation on logout, zero JWT secret-rotation headaches, zero raw tokens persisted in DB/logs). Eval tokens carry longer competition-friendly expiry (e.g., 24h) and mark `users.is_eval = true`.

### ADR-013: Database, Python Tooling & Hosting Platform
- **Status:** Accepted (DB/Python stack) · Proposed (App hosting)
- **Decisions confirmed in Phase 0.5:**
  - **Database & ORM:** PostgreSQL with **SQLAlchemy 2.x** and **Alembic** migrations.
  - **Managed Database Provider:** **Neon** (proposed managed PostgreSQL provider; use pooled/direct URL with `sslmode=require`).
  - **Python Environment Management:** **`uv`** (avoids WindowsApps Python stub and ensures reproducible lockfile).
- **App Hosting Options (select before Phase 2 smoke deploy):**
  - **Option A (Recommended):** Railway / Render / Fly.io single Docker service connecting to Neon PostgreSQL.
  - **Option B:** Cloud Run / VPS connecting to Neon PostgreSQL.
- **Uptime check:** Verify Neon compute pause/cold-start and free-tier quotas plus app host sleep policies so `/mcp` remains reachable through **31 Jan 2027**.

### ADR-014: Competition Timing & Git History Conflicts
- **Status:** Open (owner to clarify with organizer)
- **Issues identified from `TWIGGY_BRIEF.md`:**
  1. Dashboard shows **27 Dec 2026 11:59 PM IST**; public rules showed **26 Dec 2026 11:59 PM IST**. **Action:** Target **26 Dec 2026 11:59 PM IST**.
  2. Dashboard requests **commits across five days**, while today is **24 Dec 2026** (post-21 Dec unlock). Local Git was initialized on `main` in Phase 0.5 (no remote, no commits yet). **Action:** Never backdate commits; make genuine incremental commits and verify timing expectations with the organizer.

### ADR-015: CodeRabbit CLI Review Workflow
- **Status:** Accepted (Phase 0.5)
- **Context:** Verified installed `coderabbit.exe` `0.9.9` help flags (`review`, `config`, `doctor`) rather than assuming flags.
- **Supported Workflow:**
  - Before committing (working tree changes + new files): `coderabbit review --uncommitted --include-untracked --agent`
  - After committing on feature branch vs `main`: `coderabbit review --base main --agent`
  - Committed-only review: `coderabbit review --committed --agent`
  - Optional strict gate: add `--gate major` (exits `2` on major/critical findings)
  - Readiness check: `coderabbit doctor`
- **Note:** Verify findings before applying fixes. Never run review commands with flags not confirmed by `coderabbit review --help`.

### ADR-016: Phase 5A Gemini Model, MCP Client & Tool-Exposure Decisions
- **Status:** Accepted (Phase 5A — `feature/genie-agent`)
- **Decisions:**
  - **SDK & default model:** Install official `google-genai==2.34.0` (`>=2.34.0,<3.0` in `backend/pyproject.toml` so `FunctionDeclaration.parameters_json_schema` and `thought_signature` are guaranteed available). Default `LLM_MODEL` / `GEMINI_MODEL` to **`gemini-3.5-flash-lite`** because `gemini-2.5-flash` is deprecated and auto-routes to `gemini-3.5-flash-lite` effective 1 Dec 2026. Keep `LLM_PROVIDER` interchangeable (`gemini` / `mock`; `mock` forbidden when `APP_ENV=production` and never used as a silent fallback).
  - **Withhold `place_order` from LLM:** `LLM_EXPOSED_MCP_TOOLS` exposes 7 tools; `place_order` is reserved strictly for the Phase 5B deterministic `ApprovalGate` after explicit user consent (and distinct second approval above `₹2,000.00`).
  - **Schema conversion:** Convert Pydantic v2 MCP JSON Schemas directly to JSON Schema 2020-12 / OpenAPI 3.1 `parameters_json_schema` (`"type": ["<t>", "null"]`, `Decimal` unions normalized to exact string format).
  - **Secret separation & single-task MCP client:** `ToolCallResponse.data` is always redacted and size-bounded (safe by default); `server_data` (`repr=False, exclude=True`) preserves untruncated server-only data for `ApprovalGate` vault extraction. `McpToolClient` uses `httpx.ASGITransport` (recommended inside live FastAPI / Vercel Fluid Compute where lifespan is already running) or validated `MCP_INTERNAL_BASE_URL`, enforces single-task `async with` lifecycle, and never retries calls automatically.
  - **Canonical streaming contract:** 14 discriminated `AgentEvent` models in `backend/app/agent/events.py` (`docs/CHAT_PROTOCOL.md` reconciled from earlier 12-event draft).
  - **Constraint rule from Phase 3E:** `GENIE_SYSTEM_INSTRUCTION` mandates `open_only=true` for orderable searches (omitting it surfaced closed `R091` with 3 dishes).

### ADR-017: Phase 5B Conversation Persistence, Encrypted Approval Vault, Shared Quota & Turn Guards
- **Status:** Accepted (Phase 5B — `feature/genie-agent`)
- **Decisions:**
  - **Additive migration `0003_agent_conversations` (local disposable DBs only during Phase 5B):** Adds 4 tables (`chat_sessions`, `chat_messages`, `tool_audit_logs`, `llm_quota_buckets`) with zero modifications to existing commerce tables. Shared dev and prod Neon remain intentionally at `0002_checkout_context` until explicitly authorized.
  - **Zero-DB-bypass boundary preserved:** Concrete SQLAlchemy adapters (`backend/app/services/agent_store.py`) and Fernet crypto (`backend/app/services/approval_vault.py`) live outside `backend/app/agent/`; `app/agent/` depends strictly on pure protocols (`ConversationStoreProtocol`, `ApprovalVaultProtocol`, `QuotaLimiterProtocol`) in `app/agent/state.py`.
  - **Encrypted approval vault (`AGENT_APPROVAL_KEY`):** Fernet AEAD (`AES-128-CBC + HMAC-SHA256`) encrypts canonical JSON envelopes binding `(user_id, conversation_id, preview_ref, cart_version, total, restaurant_id, delivery_address, constraints_hash, expires_at)` plus secret `kind` (`confirmation_id` vs `extra_approval_token`). Decryption verifies every field with UTF-8 `hmac.compare_digest` (supports Unicode delivery addresses). Never auto-generates keys at startup.
  - **Short-transaction concurrency & early-close cleanup:** Turn lease acquired with `expected_version=snapshot.version` (`409 TURN_CONFLICT` on stale snapshot/concurrent turn) and committed BEFORE any external LLM/MCP await. `MessageStartEvent` sits inside `try/finally` so early iterator close releases the lease. Pending preview invalidations commit before fallible LLM work; confirmed `order_id` commits immediately after `place_order` succeeds (before optional `view_cart` refresh or yields); expired-approval cleanup commits before raising `APPROVAL_EXPIRED`.
  - **Shared DB-backed quota (`llm_quota_buckets`):** Atomic PostgreSQL `INSERT ... ON CONFLICT DO UPDATE` / SQLite conditional update enforces **`12 RPM` global**, **`450 RPD` global**, and **`6 RPM` per user** safely below Google AI Studio's confirmed free-tier caps (`15 RPM / 250,000 input TPM / 500 RPD` on `gemini-3.5-flash-lite`).
  - **Generic turn deadline & cleanup reserve:** `AGENT_TURN_DEADLINE_SECONDS=120` with `AGENT_CLEANUP_RESERVE_SECONDS=15` (validated `< deadline`), well below Vercel Fluid Compute's `300s` `maxDuration`.
  - **Generic NL quality & safety guards (`constraints.py`, `orchestrator.py`):** Negation-safe spice vocabulary (`"spicy" -> min_spice_level=4`, compatible opposing bounds preserved), exact `Decimal` budget extraction with non-money unit lookahead, unambiguous `restaurant_rating` vs `dish_rating` views + deterministic verified options suffix, duplicate dish-name preservation, active `city`/`diet` enforcement, clause-aware affirmative command classifiers, `READ_ONLY_TURN_GUARD`, and **`PREVIEW_ONLY_TURN_GUARD`** (added after genuine Phase 5B live Turn 5 finding where Gemini silently shrunk cart quantity `2 → 1` under stale `budget="299.99"`).
  - **Authoritative `server_data` usage:** All approval freshness checks, `place_order` response parsing, post-write cart reconciliation, and `CartSnapshot.model_validate` calls read untruncated `ToolCallResponse.server_data` (falling back to `.data` only when `server_data` is `None`), redacting strictly for UI/LLM output.

### ADR-018: Phase 5C Authenticated SSE Streaming Architecture, Thread Offload & Pacific Daily Quota
- **Status:** Accepted (Phase 5C — `feature/genie-agent`; checkout sign-off held per Codex [INDEPENDENT_AGENT_REVIEW.md](INDEPENDENT_AGENT_REVIEW.md))
- **Decisions:**
  - **Single-producer bounded-queue SSE streaming (`backend/app/api/chat.py`):** `POST /api/chat/stream` spawns ONE `asyncio.Task` running `GenieOrchestrator.run_turn()` so `McpToolClient` initialization, tool calls, cleanup, and DB turn-lease release stay in the exact same owning task. Pre-stream failures (`401`/`404`/`409`/`410`/`422`/`503`) propagate via a startup handshake `asyncio.Future` before `StreamingResponse` emits `200 OK`.
  - **No inner shield around `gen.aclose()`:** CodeRabbit identified that wrapping `gen.aclose()` in a new `anyio.CancelScope(shield=True)` risks violating AnyIO LIFO exit order if an inner MCP task group cancel scope is open; producer `finally:` closes `gen` directly in its owning task.
  - **Preserve frames on normal completion:** `await queue.put(None)` waits for slow consumers so zero queued SSE frames are dropped on normal exit; nonblocking `_put_sentinel_nowait` runs strictly on cancellation.
  - **Non-blocking auth:** `_authenticate_short_session()` executes via `await anyio.to_thread.run_sync(...)` returning detached `(user_id, default_budget, raw_token)` scalars before `db.rollback()` so synchronous SQLAlchemy I/O never blocks the async loop or pins a pooled connection across a `120s` stream. Auth runs strictly before `vault_factory()` so unauthenticated calls always receive `401`, never `503`.
  - **UI-safe conversation endpoints:** `GET /api/chat/sessions`, `GET /api/chat/sessions/{conversation_id}`, and `GET /api/chat/sessions/{conversation_id}/messages` enforce ownership (`404 SESSION_NOT_FOUND`), stable pagination, and strip `tool_audit`, encrypted vault fields, `thought_signature`, `provider_metadata`, `reasoning`, and `thinking`.
  - **UTF-8 SSE framing:** `encode_agent_event_sse()` serializes redacted payloads with `ensure_ascii=False` (preserving `₹`, `Café`, Tamil) with `Cache-Control: no-cache, no-store, no-transform`, `X-Accel-Buffering: no`, and `: keep-alive\n\n` every `15s`.
  - **Pacific daily quota bucket (`America/Los_Angeles`):** `DatabaseQuotaLimiter` derives `day_key` in `America/Los_Angeles` (DST-aware) to align with Gemini's documented midnight Pacific daily quota reset. *(Reconciled in Phase 5B.6 — see ADR-019.)*
  - **Atomic SQLite lease/approval updates & error version bump:** Conditional `UPDATE ... WHERE ... rowcount == 1` protects SQLite legacy transactions against overlapping leases (`test_atomic_lease[sqlite]` now passes) and single-use approval races; `release_turn_lease_on_error()` increments `version` to invalidate stale pre-failure snapshots.
  - **Codex Phase 5B.5 hold (historical):** Resolved locally in Phase 5B.6 (ADR-019); live Gemini re-check, Neon `0003`, and Vercel deploy remain pending.

### ADR-019: Phase 5B.6 Guardrail Remediation, Default-Deny Write Policy, UTC Normalization & `client_request_id` Deferral
- **Status:** Accepted (Phase 5B.6 — `feature/genie-agent`, verified offline/locally; zero live Gemini calls, Neon untouched at `0002_checkout_context`)
- **Decisions:**
  - **Exclusive XOR consent:** `ChatStreamRequest` enforces `bool(message) != (approval_action is not None)` (`422 VALIDATION_ERROR`), and `ApprovalGate.evaluate_and_execute()` independently rejects mixed text + button consent with `CONTRADICTORY_CONSENT`. `_EXPLICIT_YES_RE` accepts `confirm/approve (it | the order | my order)` (caught by `test_agent_guardrail_remediation.py`).
  - **Default-deny turn write policy & cancellation auth:** Replaced fragile phrase blocklists with clause-level `classify_turn_permissions()` (`allow_cart_mutation`, `allow_constraint_change`, `allow_preview`, `allow_cancel`) plus affirmative `is_cancellation_authorized()` (`CANCELLATION_NOT_AUTHORIZED`), unified `enforce_effective_constraints()` across `search_restaurants`/`get_menu`/`add_to_cart`/`preview_order`, coordinated allergen span scanning, `explicit_budget_change` clamped to profile budget, strict `parse_remove_target()`, and `resolved_dish_id` `REFERENCE_MISMATCH` enforcement.
  - **Factual prose verification without losing pure-prose streaming:** Pure conversational replies stream unbuffered; once factual commerce tools run, step prose is buffered and checked via `_prose_contradicts_verified_facts()` before emission to SSE or persistence in `chat_messages` (blocking false prices, ETAs, ratings, fabricated `D\d{4}` IDs, and false placed/cancelled claims).
  - **Instant identity (UTC) vs calendar reset policy (`America/Los_Angeles`):** `_as_aware_utc`, `_parse_iso_dt`, and `_canonical_binding` normalize all aware datetimes via `.astimezone(UTC)` so Fernet approval bindings and RPM keys agree across `UTC`, `Asia/Kolkata`, and `America/Los_Angeles` PostgreSQL sessions. Daily RPD reset stays `America/Los_Angeles` (ADR-018) matching Gemini's documented midnight Pacific reset; `tests/test_independent_agent_storage.py` updated minimally (recorded separately in [AGENT_GUARDRAIL_REMEDIATION.md](AGENT_GUARDRAIL_REMEDIATION.md)).
  - **Lease, atomic state exit, deadline & reload cleanup:** `consume_pending_approval_atomic` transitions `AWAITING_CONFIRMATION`/`AWAITING_EXTRA_APPROVAL` → `CART_ACTIVE`/`IDLE` atomically; `save_and_release_turn` requires unexpired `turn_lease_expires_at > now`; `has_budget_for_call()` runs immediately before `ApprovalGate`/MCP dispatch; `_clear_expired_pending_on_read()` hides and clears expired previews (when no live lease exists) in both `get_session_detail` and `get_session_detail_safe`.
  - **`client_request_id` deferral (historical — superseded by ADR-020):** Originally left correlation-only in Phase 5B.6; durable per-user `0004_chat_request_idempotency` added in Phase 5C.5.
  - **Historical preservation & CodeRabbit drop (historical — retried cleanly in ADR-020):** `docs/INDEPENDENT_AGENT_REVIEW.md` findings preserved (`:7` local path sanitized to `.` in Phase 5C.5). Phase 5B.6 CodeRabbit dropped after `6m46s` with `TRPCWebSocketClosedError` (`CR_EXIT=1`); Phase 5C.5 retry completed cleanly.

### ADR-020: Phase 5C.5 Durable Idempotency (`0004`), Pre-Tool Stream Verification & CodeRabbit Hardening
- **Status:** Accepted (Phase 5C.5 — `feature/genie-agent`, committed locally; shared Neon stays at `0002_checkout_context`)
- **Decisions:**
  - **Durable `chat_request_idempotency` (`0004_chat_request_idempotency`, forward-only):** Composite PK `(user_id, client_request_id)`, SHA-256 `request_hash`, `attempt_token` UUID (prevents stale zombie attempts from overwriting re-acquired claims), write-ahead `wrote_mutation` committed via `on_before_mutation` **before** every non-idempotent MCP call (`add_to_cart`, `place_order`, `cancel_order`), scrubbed UI-safe `response_events_json`, and opportunistic `24h` per-user retention pruning. Replays completed requests (`X-Idempotent-Replay: true`), rejects concurrent duplicates (`409 REQUEST_IN_PROGRESS`), rejects conflicting reuse (`409 REQUEST_ID_CONFLICT`), allows safe pre-write retries (`failed_safe`), and blocks auto-replay of uncertain writes (`409 REQUEST_OUTCOME_UNCERTAIN` with read-only `details.cart`). Honestly notes that cross-transaction crash between `/mcp` commit and `completed` yields `failed_uncertain` (no cross-transaction exactly-once claim).
  - **Pre-tool & post-tool factual stream safety:** `_PreToolStreamGuard` preserves safe incremental streaming (`"Sure! "`, `"partial-before-disconnect"`, `"₹272 Café வணக்கம்\nLine 2"`) while holding partial claim prefixes (`\s*$`), decimal-safe sentence boundaries (`(?<=[.!?])(?=\s|$)|(?<=\n)`), and sentence-latching until verification (`has_verified_tool_results=False`). Post-tool verification keeps `restaurant_rating` vs `dish_rating` distinct per entity and populates evidence sets for `get_menu`, `track_order`, and `cancel_order`.
  - **Additional CodeRabbit `16`-finding hardening (`CR_EXIT=0`, `76` files):** Uncertainty/conditional write rejection (`constraints.py`), `"no non-veg"` negation stripping, explicit order UUID precedence on track/cancel fast paths, explicit `mode="clear"` guard (`CLEAR_NOT_AUTHORIZED`), `pending_operation` clarification-answer authorization (`"make it two"` → `"D2114"`), atomic conditional `UPDATE`s on `save_and_release_turn` / `clear_pending_approval_on_edit` / `record_placed_order_atomic` / `release_turn_lease_on_error`, typed `ApiError` in `FRONTEND_API_CONTRACT.md`, and `0003` + `0004` (`alembic upgrade head`) in `DEPLOYMENT.md`.
  - **Repository hygiene & local checkpoint:** Sanitized `docs/INDEPENDENT_AGENT_REVIEW.md:7` path to `.`. Authorized local Git commit on `feature/genie-agent` only (no push, merge, deploy, or Neon migration).
