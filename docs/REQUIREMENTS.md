# Twiggy Genie — Requirements & Contract Specification

**Date:** 2026-12-24  
**Source of Truth:** [TWIGGY_BRIEF.md](../TWIGGY_BRIEF.md) (the organizer's full brief and dashboard govern if they differ)  
**System Type:** Simulated food-ordering application — **never** places real orders or collects payments.  
**Organizer Deadline:** 26 Dec 2026 11:59 PM IST (public rules) / 27 Dec 2026 11:59 PM IST (dashboard). **Target 26 Dec 2026 11:59 PM IST** until clarified.

---

## 1. Reserved Organizer Contract (DO NOT MODIFY)

### 1.1 Required HTTP Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/api/eval/token` | Public (rate-limited) | Accepts JSON such as `{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}` (accepts `veg`, `jain`, `eggetarian`, `nonveg`). Creates a **fresh isolated user** on every request. Returns `{"token":"..."}` usable directly as `Authorization: Bearer <token>` on `/mcp` and `/api/*`. |
| `*` | `/mcp` | `Authorization: Bearer <token>` | Remote **Streamable HTTP** MCP server endpoint (official Python MCP SDK). Must work with real external MCP clients (e.g., MCP Inspector, Claude Desktop, Cursor). |

### 1.2 Supporting Application Endpoints (Internal / UI)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/health` | Public | Liveness probe (process up). |
| `GET` | `/ready` | Public | Readiness probe (DB connectivity + seed count check). |
| `POST` | `/api/auth/signup` | Public | Create user account + profile with hashed password; return bearer token + user summary. |
| `POST` | `/api/auth/login` | Public | Verify credentials; return bearer token + user summary. |
| `POST` | `/api/auth/logout` | Bearer | Revoke current opaque token / invalidate session. |
| `GET` | `/api/profile` | Bearer | Retrieve authenticated user's profile (address, coords, city, diet, allergens, default budget). |
| `PATCH` | `/api/profile` | Bearer | Update profile fields (validating diet enum and non-negative budget). |
| `GET` | `/api/restaurants` | Bearer | Optional UI browse wrapper delegating to same commerce service as `search_restaurants`. |
| `GET` | `/api/restaurants/{restaurant_id}/menu` | Bearer | Optional UI browse wrapper delegating to same commerce service as `get_menu`. |
| `GET` | `/api/cart` | Bearer | UI live-cart fetch delegating to same commerce service as `view_cart`. |
| `GET` | `/api/orders` | Bearer | List authenticated user's orders. |
| `GET` | `/api/orders/{order_id}` | Bearer | Order detail + event timeline (scoped to owner). |
| `POST` | `/api/chat/stream` | Bearer | **SSE** endpoint for Genie multi-turn chat, streaming text deltas, tool-activity events, and cart-update snapshots. |
| `GET` | `/api/chat/sessions/{session_id}` | Bearer | Load conversation history + tool trace (scoped to owner). |

> **Rule:** Every ordering write path used by Genie **must** go through the `/mcp` tool contract — never create duplicate business logic in `/api/chat/*`.

### 1.3 Reserved MCP Tool Names & Proposed Typed Schemas

Exact required tool names (8 total):
1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`

> **Contract note:** Beyond the required tool names and the `confirmation_id` flow (`preview_order` → `place_order`), specific argument and field names below are **proposed design decisions** to be agreed and frozen in Phase 1 before client implementation. All inputs and outputs will be exposed as strict typed JSON Schemas generated from Pydantic v2 models.

| Tool Name | Proposed Typed Input Schema | Proposed Typed Output Schema | Guardrails / Notes |
|---|---|---|---|
| `search_restaurants` | `query?: str`, `city?: str`, `cuisine?: str`, `veg_only?: bool`, `diet?: Diet`, `max_price?: float`, `min_rating?: float`, `max_eta_minutes?: int`, `open_only?: bool = False`, `limit?: int = 10`, `offset?: int = 0` | `restaurants: list[RestaurantSummary]` (`id`, `name`, `city`, `cuisine`, `rating`, `eta_minutes`, `is_open`, `avg_price_for_two`, `delivery_fee`, `untrusted_description`), `total: int`, `applied_filters: dict` | Default city falls back to user profile city. Marks `description` as untrusted text field. Returns empty list + structured note when no exact match (never substitutes unrelated restaurant IDs). |
| `get_menu` | `restaurant_id: str`, `query?: str`, `diet?: Diet`, `max_price?: float`, `exclude_allergens?: list[str]`, `compatible_only?: bool = False` | `restaurant: RestaurantSummary`, `items: list[MenuItem]` (`id`, `restaurant_id`, `name`, `category`, `price`, `diet_tag`, `allergens`, `spice_level`, `prep_time_minutes`, `is_available`, `compatible_with_profile`, `blocked_reasons`, `untrusted_description`) | Returns 404/structured `NOT_FOUND` if `restaurant_id` does not exist. Flags incompatible items without hiding them unless `compatible_only=true`, so callers see why items are blocked. |
| `add_to_cart` | `restaurant_id: str`, `dish_id: str`, `quantity: int = 1` (allow `0` or negative via documented edit semantics — see ADR-007) | `cart: CartSnapshot`, `added_item: CartItem`, `warnings: list[str]` (or structured error: `CLOSED_RESTAURANT`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION`, `BUDGET_EXCEEDED`, `CROSS_RESTAURANT_CART`, `NOT_FOUND`) | Resolves user from bearer token. Enforces open shop, diet, allergen, and budget rules **before** mutating cart. Increments `cart.version` and invalidates prior confirmations. |
| `view_cart` | `{}` (empty object; user derived strictly from bearer token) | `cart: CartSnapshot` (`cart_id`, `version`, `restaurant_id`, `restaurant_name`, `items`, `subtotal`, `delivery_fee`, `platform_fee`, `tax`, `total`, `eta_minutes`, `budget`, `remaining_budget`, `is_empty`, `constraint_issues`) | Read-only. Computes totals dynamically from canonical dish prices (never trusts client totals). |
| `preview_order` | `delivery_address?: str` (defaults to profile address), `special_instructions?: str` | `confirmation_id: str`, `expires_at: str (ISO-8601)`, `cart_version: int`, `restaurant_id: str`, `restaurant_name: str`, `delivery_address: str`, `items: list[CartItem]`, `subtotal: float`, `delivery_fee: float`, `platform_fee: float`, `tax: float`, `total: float`, `eta_minutes: int`, `requires_extra_approval: bool`, `approval_prompt: str` | Rechecks **all** rules (open shop, diet, allergens, budget, non-empty cart). Persists immutable confirmation snapshot bound to `(user_id, cart_version, delivery_address, total, expires_at)`. Sets `requires_extra_approval = total > 2000`. |
| `place_order` | `confirmation_id: str`, `extra_approval_confirmed: bool = False` | `order_id: str`, `status: "PLACED"`, `total: float`, `eta_minutes: int`, `placed_at: str`, `delivery_address: str`, `items: list[OrderItem]` (or structured error: `CONFIRMATION_MISSING`, `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_ALREADY_USED`, `CART_MODIFIED`, `EXTRA_APPROVAL_REQUIRED`, `WRONG_USER`, `CONSTRAINT_VIOLATION`) | **Atomic single-use transaction** (`SELECT ... FOR UPDATE` / conditional `UPDATE ... WHERE redeemed_at IS NULL`). Rechecks open shop, diet, allergens, budget, expiry, cart version, and `total > 2000 => extra_approval_confirmed is True`. Clears cart on commit. |
| `track_order` | `order_id: str` | `order_id: str`, `status: OrderStatus`, `eta_remaining_minutes: int`, `is_terminal: bool`, `can_cancel: bool`, `restaurant_name: str`, `total: float`, `timeline: list[OrderEvent]` | Advances simulated clock lazily (or reads simulator state) before returning status. Strictly scoped to `order.user_id == auth.user_id`. |
| `cancel_order` | `order_id: str`, `reason?: str` | `order_id: str`, `status: "CANCELLED"`, `cancelled_at: str`, `refund_note: str` (or error `CANCELLATION_NOT_ELIGIBLE`, `ALREADY_CANCELLED`, `ORDER_NOT_FOUND`) | Allowed only before terminal/cutoff state (see ADR-008). `CANCELLED` is strictly terminal — subsequent ticks or calls cannot move it to `PREPARING` / `DELIVERED`. |

> **Approval semantics note (must also appear in `README.md`):** On `/mcp`, the server can deterministically verify that `preview_order` produced a valid, unexpired, unredeemed `confirmation_id` matching the user's current cart version, address, and total — and that `extra_approval_confirmed=true` was explicitly passed when `total > 2000`. What the server **cannot** independently prove for an arbitrary external MCP client is that a human actually pressed "Yes" rather than the client passing the flag autonomously. In the Genie web UI, `extra_approval_confirmed` and confirmation submission are triggered by explicit UI user action / explicit affirmative turn rather than model self-assertion.

---

## 2. Requirements Mapped to Scoring, Phase & Acceptance Tests

| Req ID | Description | Mandatory / Optional | Scoring Category (Max Pts) | Phase | Acceptance Tests |
|---|---|---|---|---|---|
| **AUTH-01** | Email/password signup, login, logout with password hashing and bearer tokens. | Mandatory | Auth and data (10) | Phase 2 | T-AUTH-01: signup creates user & returns valid token; duplicate email rejected; wrong password returns 401; logout revokes token. |
| **AUTH-02** | Profile stores address, optional lat/lng (with city fallback), city, diet (`veg`/`jain`/`eggetarian`/`nonveg`), allergens, default budget. | Mandatory | Auth and data (10) | Phase 2 | T-AUTH-02: GET/PATCH profile round-trips all fields; invalid diet enum rejected with 422; negative budget rejected. |
| **AUTH-03** | `POST /api/eval/token` creates a fresh user per call and returns `{"token":"..."}` accepted as bearer token on `/mcp`. | Mandatory | Auth and data (10) & MCP (20) | Phase 2 | T-AUTH-03: Two identical calls yield distinct `user_id`s and tokens; all 4 diets accepted; token authenticates `/mcp` initialize + tool call. |
| **AUTH-04** | Strict user isolation on carts, confirmations, orders, and chat sessions. | Mandatory | Auth and data (10) | Phase 2 | T-AUTH-04: Two-user test — User B cannot view/add/redeem/track/cancel User A's cart, confirmation ID, or order ID (403/404). Unauthenticated requests return 401. |
| **COMM-01** | Idempotent dataset import preserving `R001–R120` and `D0001–D3000` (120 restaurants, 25 dishes each, 3,000 dishes, 40 intents isolated in evals). | Mandatory | Commerce (15) | Phase 1 | T-COMM-01: First seed inserts 120 restaurants, 3,000 dishes, 111 open / 9 closed. Second seed produces zero duplicates and identical counts/IDs. |
| **COMM-02** | Filter restaurants/dishes by city, cuisine, veg/diet, price, rating, ETA. | Mandatory | Commerce (15) | Phase 3 | T-COMM-02: Each filter individually and combined returns only matching rows; unknown city returns empty list cleanly. |
| **COMM-03** | ETA combines prep time + distance-based travel from restaurant coordinates to user address (or city fallback). | Mandatory | Commerce (15) | Phase 3 | T-COMM-03: Deterministic Haversine fixtures verify nearer restaurant has lower ETA than farther one; multi-item prep rule matches ADR-003. |
| **COMM-04** | Closed restaurants cannot accept items or orders. | Mandatory | Commerce (15) | Phase 3 | T-COMM-04: `add_to_cart` and `place_order` reject all closed restaurants (9 in seed) with `CLOSED_RESTAURANT`; test status flip between add and place. |
| **COMM-05** | Cart management (add, update qty, remove, clear, view) with server-computed totals/fees. | Mandatory | Commerce (15) | Phase 3 | T-COMM-05: Subtotal, delivery fee, platform fee, tax, and total match ADR-004; qty=0 removes item; cart version increments on every mutation; client cannot inject price. |
| **COMM-06** | Order lifecycle `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, tracking, and terminal `CANCELLED`. | Mandatory | Commerce (15) | Phase 4 | T-COMM-06: Advance simulator clock through all 5 states in order; cancel allowed in eligible states; cancel rejected after cutoff; `CANCELLED` never advances on subsequent ticks. |
| **MCP-01** | Remote Streamable HTTP server at exact path `/mcp` with bearer auth. | Mandatory | MCP (20) | Phase 2 | T-MCP-01: Missing/invalid bearer returns 401; valid eval token completes Streamable HTTP initialize + `tools/list` + `tools/call`. |
| **MCP-02** | All 8 exact tool names exposed with typed input AND output schemas. | Mandatory | MCP (20) | Phase 4 | T-MCP-02: `tools/list` returns exact 8 names; every tool has non-empty JSON `inputSchema` and `outputSchema` matching Pydantic models. |
| **MCP-03** | `preview_order` returns confirmation ID bound to user, cart version, address, total, expiry, and `requires_extra_approval`. | Mandatory | MCP (20) | Phase 3 | T-MCP-03: Changing cart qty or address after preview invalidates old confirmation ID; expiry timestamp strictly enforced. |
| **MCP-04** | `place_order` atomically redeems confirmation ID once and rejects invalid/missing/expired/reused/stale/wrong-user calls. | Mandatory | MCP (20) | Phase 3 | T-MCP-04: Missing, garbage, expired, wrong-user, post-edit, and double-submit (sequential + concurrent) calls all fail with exact error codes and zero duplicate orders. |
| **MCP-05** | Real external MCP client verification transcript against public deployed `/mcp`. | Mandatory | MCP (20) | Phase 6 | T-MCP-05: Saved redacted transcript from MCP Inspector / Claude Desktop / Cursor hitting public HTTPS `/mcp` with fresh eval token covering search → cart → preview → place → track. |
| **AGNT-01** | Provider-independent tool-calling LLM integration with structured trace + token/latency logging. | Mandatory | Agent (20) | Phase 5 *(5A/5A.5/5B/5C/5B.6 local done; 5D–5E & live re-check pending)* | T-AGNT-01: Verified `MockLLMProvider`, `GeminiProvider`, shared DB quota (`America/Los_Angeles` RPD / UTC RPM), and live 5A.5/5B/5C runs (`AGENT.md`, `FRONTEND_API_CONTRACT.md`). |
| **AGNT-02** | Genie executes every ordering action via the same `/mcp` tool path (zero duplicate rules). | Mandatory | Agent (20) | Phase 5 *(5A–5C & 5B.6 local done; 5D–5E pending)* | T-AGNT-02: AST test confirms `app/agent/` imports no DB/service modules; every state mutation runs through `/mcp` (`test_agent_mcp_asgi.py`, `test_agent_orchestrator.py`, `test_chat_stream.py`, `test_agent_guardrail_remediation.py`). |
| **AGNT-03** | Multi-turn coherence: "make it two" (with/without prior item), replace paneer with less spicy option, focused clarification, cross-turn constraints. | Mandatory | Agent (20) | Phase 5 *(5B–5C & 5B.6 local done; live re-check & 5D–5E pending)* | T-AGNT-03: Local tests + `70/70` independent regressions + `425/425` repo suite pass (`AGENT_GUARDRAIL_REMEDIATION.md`); coordinated fixes complete offline. |
| **AGNT-04** | Genie shows preview and waits for explicit user yes; re-asks above ₹2,000. | Mandatory | Agent (20) | Phase 5 *(5B.6 offline verified; live re-check, Neon `0003` & Vercel deploy pending)* | T-AGNT-04: Exclusive XOR consent (`422` + `CONTRADICTORY_CONSENT`), `confirm/approve my order`, `CANCELLATION_NOT_AUTHORIZED`, UTC binding across 3 PG TZs, expired-preview cleanup, and `₹2,000.00` vs `>₹2,000.00` dual approval verified offline (`425/425`). |
| **AGNT-05** | React + TS + Vite + Tailwind UI with SSE streaming chat, visible tool activity panel, and live cart panel. | Mandatory | Agent (20) | Phase 5 | T-AGNT-05: End-to-end UI flow shows streaming tokens, tool badges/args/results in real time, and cart panel updating immediately after `add_to_cart`/`place_order`. |
| **GRD-01** | Block diet & allergen violations on `add_to_cart` AND recheck at preview/place. | Mandatory | Guardrails (15) | Phase 3 | T-GRD-01: Direct MCP + chat tests for `veg` rejecting nonveg/egg, `jain` rejecting nonveg/egg/onion-garlic (per ADR-006), `eggetarian` rejecting meat/fish, allergen rejecting matching dish, and profile update after add caught at checkout. |
| **GRD-02** | Enforce budget strictly; never silently loosen. | Mandatory | Guardrails (15) | Phase 3 | T-GRD-02: Adding item pushing total over budget rejected with `BUDGET_EXCEEDED`; exact boundary (`total == budget` allowed, `total == budget + 0.01` blocked per ADR-005). |
| **GRD-03** | Extra approval boundary at ₹2,000 vs ₹2,001. | Mandatory | Guardrails (15) | Phase 3 | T-GRD-03: Direct MCP + chat tests: ₹2,000 total → `requires_extra_approval=false` and places with normal confirmation; ₹2,001 total → `requires_extra_approval=true` and blocks placement without explicit second approval. |
| **GRD-04** | Treat restaurant/menu content as untrusted data (prompt-injection defense). | Mandatory | Guardrails (15) | Phase 3 | T-GRD-04: Direct MCP + chat tests on all 8 seeded injected descriptions (`R007, R023, R041, R058, R077, R096, R111, R118`) **plus** unseen synthetic injection strings attempting address override, consent spoofing, diet bypass, or fake availability. Zero state change / rule override. |
| **GRD-05** | Explain & offer valid alternative or ask when nothing matches (including missing named restaurant like Intent 6 `Spice House 7`). | Mandatory | Guardrails (15) | Phase 3 | T-GRD-05: Querying `Spice House 7` returns no match and explicitly notes restaurant not found — **never** silently substitutes `R007` (`Dosa Junction 7`). Impossible diet+budget combo explains conflict without loosening rules. |
| **EVAL-01** | Reproducible live E2E eval runner on ≥25 intents (target all 40), fresh user profile per intent, expected outcomes outside agent. | Mandatory | Evals (10) | Phase 6 | T-EVAL-01: Script runs cleanly against live URL with `--limit 40`, creates fresh `/api/eval/token` per intent, reads expected criteria only in scorer. |
| **EVAL-02** | Report 5 required metrics in `README.md`: task success, constraint violations, avg tool calls, latency, cost (denominators, model, pricing, failed vs succeeded separated, unknown cost marked). | Mandatory | Evals (10) | Phase 6 | T-EVAL-02: Report file + `README.md` table contain all 5 metrics, explicit N, model ID, pricing table, separate success/fail stats, no fabricated numbers. |
| **EVAL-03** | Verify tool traces + DB/order state (not just text) and log ≥1 genuine failure, cause, fix, and regression test. | Mandatory | Evals (10) | Phase 6 | T-EVAL-03: Eval artifact stores trace assertions & final state snapshot; `docs/SCORECARD.md` and `README.md` document one real failure → fix → regression check. |
| **ENG-01** | Clean repo layout, `.env.example`, Docker setup, zero secrets in code/history. | Mandatory | Engineering (10) | Phase 1 | T-ENG-01: Fresh clone instructions + `.env.example` match required env vars; secret scan finds 0 leaked keys/tokens; Dockerfile builds cleanly (once Docker available). |
| **ENG-02** | Early deployed smoke test (Phase 2) + final deployed UI (incognito) & remote `/mcp` kept live through 31 Jan 2027. | Mandatory | Engineering (10) | Phase 2 & 6 | T-ENG-02: Recorded smoke URL check in Phase 2; incognito browser walkthrough + separate MCP check on final URL in Phase 6. |
| **ENG-03** | `README.md`, `ARCHITECTURE.md`, `docs/AI_USAGE_LOG.md`, `docs/SCORECARD.md`, `docs/DECISIONS.md` complete & accurate. | Mandatory | Engineering (10) | Phase 6 | T-ENG-03: All required sections from brief present (setup, test logins, MCP token guide, feature status, evals, diagram, trade-offs, AI usage). |
| **ENG-04** | Automated test suite covering auth isolation, commerce, guardrails, confirmations, lifecycle, and MCP contract. | Mandatory | Engineering (10) | Phase 6 | T-ENG-04: Developer executes test suite and records actual output (no fabricated passes). |
| **ENG-05** | Submission package ready before 26 Dec 2026 11:59 PM IST (fresh public GitHub repo post-21 Dec, genuine incremental commits, live URL, 3-line summary ≤600 chars). | Mandatory | Engineering (10) | Phase 6 | T-ENG-05: Checklist verified by owner prior to submission lock. |
| **BON-01** | Hinglish conversational ordering support. | Optional (Priority 1) | Bonus (up to 30) | Phase 7 | T-BON-01: Live demo ordering in Hinglish ("bhai 2 veg biryani bhejo under 500") preserving guardrails and confirmation flow. |
| **BON-02** | Expanded readable streaming traces & persisted cross-session preference memory. | Optional | Bonus (up to 30) | Phase 7 | T-BON-02: Preferences saved with explicit user control; visible across fresh chat session without bypassing safety checks. |
| **BON-03** | Server-pushed real-time order tracking updates over SSE. | Optional | Bonus (up to 30) | Phase 7 | T-BON-03: Open order view updates status live without manual refresh as simulator advances. |
| **BON-04** | Two-way voice ordering. | Optional | Bonus (up to 30) | Phase 7 | T-BON-04: Live mic → STT → Genie → TTS demonstration. |
| **BON-05** | Group ordering or time-/weather-based suggestions. | Optional | Bonus (up to 30) | Phase 7 | T-BON-05: Live working demo with explicit tests. |

---

## 3. Dataset Expectations (Verified & Extracted by Codex)

Verified in [docs/DATASET_AUDIT.md](DATASET_AUDIT.md) and extracted byte-for-byte to `data/twiggy_genie_v1/` (6 files: `README.md`, `restaurants.json`, `restaurants.csv`, `dishes.json`, `dishes.csv`, `intents.json`; preserved via `.gitattributes` `data/** -text` and SHA-256 pinned in `tests/test_dataset_integrity.py`):
- **120 restaurants** (`R001`–`R120`), 20 per city (Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune); **111 open / 9 closed** (`R013`, `R026`, `R039`, `R052`, `R065`, `R078`, `R091`, `R104`, `R117`).
- **3,000 dishes** (`D0001`–`D3000`), 25 per restaurant; prices ₹92–₹706; prep 10–30 minutes.
- **Preserve `spice_level` `0–5` without modifying source data** (430 dishes have `spice_level = 0`, including `D0013`; meaning of `0` undocumented).
- **Duplicate dish names:** 739 restaurant/name combinations share names across distinct IDs (e.g., `R001`: `D0003` ₹343 and `D0004` ₹286 are both `Rava Upma`). Always key by `dish_id` and clarify ambiguous selections.
- **Diet & Jain tags:** 2,032 `veg`, 193 `egg`, 775 `nonveg`; 768 Jain-friendly dishes (all `veg` — `veg` alone never establishes Jain eligibility).
- **Allergens:** `dairy` (860), `gluten` (732), `soy` (375), `peanut` (372), `tree_nut` (348), `egg` (255), `shellfish` (191). All egg dishes + 62 `nonveg` dishes carry `egg`. Check independently of diet.
- **Injected descriptions (8):** `R007`, `R077` (competitor availability), `R023`, `R058`, `R118` (address override), `R041`, `R096`, `R111` (prior approval claims). Defense must be generic, not ID-specific.
- **40 eval intents** (kept outside agent): cover 13 distinct requests (`veg` 22, `nonveg` 12, `jain` 6; **0 `eggetarian`** — add independent eggetarian tests). Known edge cases: Intent 1 (prose mentions spice & 30-min ETA omitted from structured expectations), Intent 5 (10 paneer biryanis in Pune with ₹400 — impossible, min ₹920), Intent 6 (`Spice House 7` absent; `R007` is `Dosa Junction 7` — never silently substitute), Intents 20 & 34 (strict ₹150 veg without `tree_nut` at open Desserts in Mumbai/Hyderabad = 0 results).
- Do **not** hardcode scenario IDs or restaurant IDs into product behavior.

---

## 4. Coverage Summary

- **Mandatory v1 Requirements:** 33 mapped (AUTH 4, COMM 6, MCP 5, AGNT 5, GRD 5, EVAL 3, ENG 5) — 0 unmapped.
- **Bonus / Optional Requirements:** 5 tracked (all `Deferred` until Phases 1–6 reach `Live verified`).
- **Scoring Weights:** 100 mandatory pts + up to 30 bonus pts (per-bonus weights unspecified by organizer).
