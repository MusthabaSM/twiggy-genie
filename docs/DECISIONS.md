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
