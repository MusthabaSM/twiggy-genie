# Twiggy Genie — Order Confirmation, Checkout & Persistent Constraints

**Phase:** 3B (hardened 3B.3 & verified 3D) · **Branch:** `feature/commerce-orders`  
**Status:** Service layer, `0002_checkout_context` migration (applied to dev Neon), persistent cart constraints, REST adapters, MCP `preview_order` / `place_order` registration, and disposable PG 18 concurrency verification complete.

---

## 1. Migration & Schema Changes (`0002_checkout_context`)

- Forward-only additive revision (`down_revision = "0001_commerce"`) with nullable columns only:
  - **`carts`:** `constraint_budget`, `constraint_diet`, `constraint_excluded_allergens` (`JSON`), `constraint_max_eta_minutes`, `constraint_preferences` (`String(250)`).
  - **`order_confirmations`:** `delivery_lat`, `delivery_lng`, `delivery_uses_fallback`, `estimated_eta_minutes`, `items_snapshot` (`JSON`), `constraints_snapshot` (`JSON`), `extra_approval_token_hash` (`String(64)` — SHA-256 digest only, never raw).
  - **`orders`:** `delivery_lat`, `delivery_lng`, `delivery_uses_fallback`, `estimated_eta_minutes`, `special_instructions` (`String(250)`), `preferences_snapshot` (`String(250)`).
- Expanded `orders` immutability trigger (`immutable_totals` on PostgreSQL; `immutable_orders_UPDATE` on SQLite) protects all new snapshot columns while still permitting `status` and `cancelled_at` updates.
- Legacy orders created prior to `0002_checkout_context` (where `estimated_eta_minutes IS NULL`) remain readable in `track_order`, falling back dynamically to current prep times and coordinates with an explicit legacy note.
- **Deployment status:** Applied to the owner-confirmed development Neon database in Phase 3D (`0001_commerce` → `0002_checkout_context (head)`, `alembic check` clean, catalogue preserved at `120 / 3,000 / 7 / 3,133`, 0 user/order rows). **Not yet applied to production.** On SQLite, `batch_alter_table` rebuilds tables; populated SQLite upgrades are deferred (empty SQLite tests and PostgreSQL in-place `ALTER TABLE` work cleanly).

---

## 2. Persistent Order-Specific Constraints

Active cart constraints persist in `carts.constraint_*` across requests so subsequent edits (e.g., `"make it two"`) never depend on the LLM repeating temporary rules:

- **Default (`reset_order_constraints=False`):** incoming `budget`, `diet`, `exclude_allergens`, and `max_eta_minutes` **merge/tighten** (minimum budget, intersected diet, unioned allergens, minimum ETA deadline). `preferences` updates display text when supplied.
- **Explicit replacement (`reset_order_constraints=True`):** replaces only temporary order-specific constraints (e.g., via `add_to_cart(mode="set_constraints", ...)`). User profile restrictions (`diet`, `user_allergens`, `default_budget`) always remain strictly authoritative and can never be weakened.
- **Invalidation & reset:**
  - Changing constraints bumps `Cart.version`, invalidating prior `OrderConfirmation` rows (`CART_MODIFIED`).
  - Clearing the cart, removing the last item, or completing `place_order` resets all five `constraint_*` columns to `NULL`.
  - `view_cart` remains strictly read-only (`FOR SHARE`) and overlays optional stricter filters without mutating the database.
  - Validation failures never mutate persisted constraints.

---

## 3. Confirmation & High-Value Approval Flow

1. **`preview_order`** validates non-empty cart, open restaurant, delivery city/coordinates, diet, allergens, budget, ETA deadline, and resolves delivery address (explicit override → saved profile address → documented eval fallback `"<City> (city-center simulated delivery)"`; non-eval users without an address receive `422 ADDRESS_REQUIRED`).
2. Persists a CSPRNG UUID `confirmation_id` (`uuid4()`) bound to `(user_id, cart_id, cart_version, restaurant_id, items_snapshot, constraints_snapshot, delivery_address, delivery_lat, delivery_lng, total, expires_at)` with configurable TTL (`CONFIRMATION_TTL_MINUTES`, default `10`).
3. **High-value boundary (`> ₹2,000.00`, exact `Decimal`):**
   - `₹1,999.99` and `₹2,000.00` → `requires_extra_approval=False`, single confirmation ID sufficient.
   - `₹2,000.01` and `₹2,001.00` → `requires_extra_approval=True` (`extra_approval_required=True`); `preview_order` returns a distinct CSPRNG `extra_approval_token` (only its SHA-256 digest is persisted). `place_order` requires **both** `extra_approval_confirmed=True` **and** matching `extra_approval_token` (constant-time digest comparison).
   - High-value approval is bound to that single preview and cannot be reused or override a `BUDGET_EXCEEDED` error.
4. **Raw `confirmation_id` and `extra_approval_token` values are never logged.**

### External MCP Trust Boundary (Honest Disclosure)

On `/mcp`, the server deterministically verifies: (a) `preview_order` ran and issued an unexpired, unredeemed `confirmation_id`, (b) cart version/items/prices/address/constraints/profile compatibility did not drift, and (c) both `extra_approval_confirmed=True` and the preview-bound `extra_approval_token` were passed when `total > ₹2,000.00`. The server **cannot** independently attest that a human pressed "Yes" inside an arbitrary external MCP client. In the upcoming Genie web UI, confirmation and high-value approval will be triggered strictly by explicit user actions, never model self-assertion or untrusted catalog text.

---

## 4. Exact MCP & Service Contract for Codex

```python
from app.services.checkout import preview_order, place_order
from app.schemas.checkout import (
    PreviewOrderInput,
    PreviewOrderResult,
    PlaceOrderInput,
    PlaceOrderResult,
)

preview_order(
    db: Session,
    user: AuthenticatedUser,
    input: PreviewOrderInput | None = None,
    *,
    now: datetime | None = None,
) -> PreviewOrderResult

place_order(
    db: Session,
    user: AuthenticatedUser,
    input: PlaceOrderInput,
    *,
    now: datetime | None = None,
) -> PlaceOrderResult
```

- **Transaction ownership:** Both services **flush without committing**. Callers own `with db.begin():` (MCP) or explicit `db.commit()` / `db.rollback()` (REST).
- **Lock order:** Strictly **`Cart → OrderConfirmation → Order`** (`FOR UPDATE` on PostgreSQL), followed by shared validation locks (`user_profiles`, `dishes`, `restaurants`).
- **Atomic redemption (updated Phase 3B.3):** On PostgreSQL (when test-only `now` is `None`), `redeem_confirmation_once` executes a single `WITH clk AS MATERIALIZED (SELECT clock_timestamp() AS ts) UPDATE order_confirmations SET redeemed_at = clk.ts FROM clk WHERE id = :confirmation_id AND user_id = :user_id AND redeemed_at IS NULL AND expires_at > clk.ts RETURNING redeemed_at`. Evaluating `clock_timestamp()` strictly once inside the atomic `UPDATE` eliminates stale timestamps from earlier lock waits and prevents intra-statement clock advance from violating `redeemed_at < expires_at`. The returned `redeemed_at` drives `orders.created_at`, initial `PLACED` history, and `carts.updated_at`.
- **Single atomic checkout writes:** Redeem confirmation → insert `Order` (with immutable delivery/ETA/instruction/preference snapshots) → insert `OrderItem` snapshots → call `record_initial_order_status(db, order, reason=None, occurred_at=redeemed_at)` → delete `CartItem` rows → unbind `restaurant_id`, reset `constraint_*`, bump `Cart.version`.
- **Test-only kwarg:** Do **not** expose `now` in MCP tool schemas.

### Structured Error Codes (`AppError`)

| Code | HTTP | Meaning |
|---|---:|---|
| `CONFIRMATION_MISSING` | `422` | `confirmation_id` omitted or blank |
| `CONFIRMATION_INVALID` | `422` / `404` | Malformed UUID, unknown ID, or another user's confirmation |
| `CONFIRMATION_EXPIRED` | `409` | `expires_at <= db_now` |
| `CONFIRMATION_ALREADY_USED` | `409` | Confirmation already redeemed (or unique conflict) |
| `CART_EMPTY` | `409` | Active cart is empty |
| `CART_MODIFIED` | `409` | Cart version, restaurant, items, or constraints drifted after preview |
| `PRICE_CHANGED` | `409` | Dish price, name, or payable total changed after preview |
| `ADDRESS_CHANGED` | `409` | Delivery address, city, or coordinates drifted after preview |
| `ADDRESS_REQUIRED` | `422` | Non-eval user lacks saved and explicit delivery address |
| `CLOSED_RESTAURANT` | `409` | Restaurant closed before checkout |
| `CITY_MISMATCH` | `409` | Restaurant city differs from profile city |
| `INVALID_LOCATION` | `409` | Invalid delivery coordinates |
| `DIET_VIOLATION` | `409` | Cart dish conflicts with profile/order diet |
| `ALLERGEN_VIOLATION` | `409` | Cart dish contains excluded allergen |
| `BUDGET_EXCEEDED` | `409` | Payable total exceeds effective budget |
| `ETA_EXCEEDED` | `409` | Estimated ETA exceeds persisted `max_eta_minutes` |
| `EXTRA_APPROVAL_REQUIRED` | `409` | Order `> ₹2,000.00` missing `extra_approval_confirmed=True` or valid `extra_approval_token` |
| `INVALID_QUANTITY` | `400` / `409` | Overflow or invalid integer quantity |

---

## 5. Authenticated REST Adapters (`backend/app/api/commerce.py`)

- `GET /api/restaurants/{restaurant_id}/menu` → `MenuResult`
- `GET /api/cart` → `CartSnapshot` (read-only; optional filter query params)
- `POST /api/cart/items` → `CartMutationResult` (`CartMutationInput`)
- `PATCH /api/cart/items/{dish_id}` → `CartMutationResult` (`PatchCartItemRequest`, exact quantity `0` removes)
- `DELETE /api/cart/items/{dish_id}` → `CartMutationResult`
- `POST /api/orders/preview` → `PreviewOrderResult` (`PreviewOrderInput`)
- `POST /api/orders/place` → `PlaceOrderResult` (`PlaceOrderInput`, HTTP `201`)

---

## 6. Phase 3B.3 Engineering Failure & Recovery (Lock-Wait Expiry)

- **Original failure:** Independent PostgreSQL 18 concurrency tests (`tests/test_checkout_postgres.py::test_expiration_while_waiting_for_lock`) reproduced expired confirmations being accepted after blocking on `profile`, `dish`, or `restaurant` locks (`3 failed, 2 passed in 17.94s`; `cart` and `confirmation` passed).
- **Why ordinary tests missed it:** Single-session SQLite tests execute without concurrent row-lock waits and inject deterministic `now` overrides, so the timestamp never drifted between lock acquisition and redemption.
- **Exact lock sequence & root cause:** `place_order` ran `Cart FOR UPDATE → OrderConfirmation FOR UPDATE → SELECT clock_timestamp() (db_now) → Profile FOR SHARE → Dish FOR SHARE → Restaurant FOR SHARE → UPDATE order_confirmations WHERE expires_at > :stale_db_now`. Waiting past `expires_at` on any secondary shared lock left `db_now` stale, so the conditional `UPDATE` still succeeded and committed an order.
- **Fix applied:** Removed premature `db_now` before `compute_locked_cart_context`; added a fresh post-lock expiry fail-fast check (not reused); moved authoritative expiry enforcement into a single-evaluation PostgreSQL `WITH clk AS MATERIALIZED (SELECT clock_timestamp() AS ts) UPDATE ... WHERE ... AND expires_at > clk.ts RETURNING redeemed_at` statement (`backend/app/services/confirmation.py`); propagated the exact returned `redeemed_at` to `Order.created_at`, `PLACED` history, and `Cart.updated_at` (`backend/app/services/checkout.py`). Strict `>` guarantees equality counts as expired.
- **Rollback guarantees:** On expiry during any lock wait, `place_order` raises `CONFIRMATION_EXPIRED` and the caller rolls back — zero order, zero order items, zero status history, unredeemed confirmation, untouched approval token, untouched cart/version/temporary constraints.
- **Post-fix verification:** 3 consecutive runs of all 5 lock-wait variants passed (`5/5` each in `19.66s`, `17.12s`, `17.39s`), 7-suite regression (`test_checkout_postgres`, `test_order_concurrency`, `test_checkout`, `test_commerce_rest`, `test_mcp_checkout`, `test_mcp_full_commerce`, `test_mcp_orders`) passed **`43 passed, 1 warning in 60.40s`**, and Ruff lint/format passed (`2/2` modified files).
- **Interview explanation:** *"Never read a deadline clock before you finish acquiring locks — a secondary `FOR SHARE` wait can push wall-clock time past expiry while your Python variable stays frozen in the past. Evaluating `clock_timestamp()` once inside a materialized CTE directly in the conditional `UPDATE ... RETURNING` ties the validity check and recorded timestamp to one atomic database instant."*
- **Classification:** Engineering / PostgreSQL concurrency defect (not an LLM evaluation failure).

---

## 7. Known Limitations

- Public Vercel deployment, external MCP Inspector transcript, React UI, Genie LLM agent, and Phase 6 live evaluations (25–40 intents) remain pending.
- `0002_checkout_context` is applied to **development Neon only** (production untouched).
- SQLite populated-table migration rebuilds with `PRAGMA foreign_keys=ON` are deferred (documented from CodeRabbit Phase 3D; PostgreSQL alters tables in place).

---

## Phase 5D.3 UI Checkout Preview & Deterministic Approval Sync

- **`OrderPreviewEvent` (backward-compatible optional UI-safe fields):** `city`, `uses_city_fallback`, `effective_budget`, `remaining_budget`, `effective_diet`, `excluded_allergens`, `order_constraints`, and `special_instructions` — zero `confirmation_id`, `extra_approval_token`, or vault ciphertext exposed. `ApprovalGate.build_preview_events()` now emits customer-facing `approval_instructions` without internal MCP parameter names and persists the sanitized `order_preview` snapshot in `chat_messages.structured_payload`.
- **Stage 1 freshness guard:** `ApprovalGate.evaluate_and_execute()` checks `live_cart.get("is_open") is False` (`CLOSED_RESTAURANT`) and `live_cart.get("compatible_with_profile") is False` (`constraint_issues[0]` / `CART_MODIFIED`) before advancing even Stage 1 of a high-value approval (`> ₹2,000.00`).
- **Frontend state transitions (`CheckoutContext.tsx` + `CheckoutSheet.tsx`):**
  - Exact integer-paise boundary (`parseMoneyToPaise` / `compareMoneyExact`): `₹2,000.00` uses standard `confirm_order`; `₹2,000.01+` requires `confirm_order` → `extra_approval_required` (`stage: 'high_value'`, **0 orders**) → distinct `confirm_high_value` after a `650 ms` stage-entry guard and single-click check (`event.detail <= 1`).
  - Live countdown ticks against server `expires_at` (never extended client-side) and pauses local expiry during active `isSubmitting`.
  - Uncertain outcome (`REQUEST_OUTCOME_UNCERTAIN`, `PLACE_ORDER_AMBIGUOUS`, `STREAM_INTERRUPTED`, `STREAM_TIMEOUT`, `STREAM_IDLE_TIMEOUT`, `STREAM_TOO_LARGE`, `INVALID_STREAM_RESPONSE`, `NETWORK_ERROR`) pauses repeated placement and runs read-only reconciliation (`GET /api/cart`, `GET /api/orders`, `GET /api/chat/sessions/{id}`) using nullable baseline IDs and strict restaurant + exact-total matching (zero blind retry; non-final Stage 1 resumes cleanly when session confirms `high_value`).
  - Local verification (zero live LLM calls, zero Neon access): `448/448` isolated backend (`6/6` `test_checkout_phase5d3.py`), `14/14` Playwright screenshots (`7` viewports, `ordersAfterStage1: 0`, `ordersAfterStage2: 1`).

---

## Phase 5D.3.1 Remediation, MCP Architecture Verification & Recovery Evidence

### 1. Actual Execution Path for Cart & Order Operations

| Surface | Endpoint / Tool | Authoritative Service | Guardrails & Approval Invalidation |
|---|---|---|---|
| Genie NL / Recommendations | `POST /api/chat/stream` → `/mcp` (`add_to_cart`, `preview_order`, `place_order`, `view_cart`, etc.) | `app.services.cart.add_to_cart`, `checkout.{preview_order,place_order}` | Full MCP Streamable HTTP path; `enforce_effective_constraints` persists conversation caps into `carts.constraint_*`. |
| UI Cart `+` / `−` / Qty `0` | `PATCH /api/cart/items/{dish_id}` | `app.services.cart.add_to_cart` (`mode="set"`) | Identical domain function (zero duplicate business logic); preserves `carts.constraint_*`, enforces diet, allergens, budget, ETA, `is_open`, single-restaurant, and bumps `Cart.version` atomically. |
| UI Cart Trash / Remove | `DELETE /api/cart/items/{dish_id}` | `app.services.cart.add_to_cart` (`mode="remove"`) | Allows repairing incompatible carts, preserves `carts.constraint_*` while non-empty, resets when empty, and bumps `Cart.version` (invalidating old confirmations). |
| UI Two-Step Clear Cart | `POST /api/cart/items` (`mode="clear"`) | `app.services.cart.add_to_cart` (`mode="clear"`) | Clears lines, unbinds restaurant, resets `carts.constraint_*`, and bumps `Cart.version` (invalidating old confirmations). |

### 2. Resolved Defects in Phase 5D.3.1

- **Persisted stale `ui_error_meta`:** Replaced single `ui_error_meta` in `backend/app/agent/orchestrator.py` with per-tool `ui_errors_by_tool` (popping on `res.ok`, persisting `error_meta` for backward compatibility plus `unresolved_errors` for multiple independent failures) and updated `ChatWorkspace.tsx` to clear only the matching resolved tool both live and on reload while retaining full `tool_activity` history.
- **Customer-facing budget wording:** Added `requested_budget` to `ExtractedConstraints` / `merge_constraints` (`backend/app/agent/constraints.py`) and `_attach_budget_language` (`orchestrator.py`) + allowlisted fields in `_scrub_error_details`. `errorPresentation.ts` now renders `"exceeding your request to stay under ₹300"` only when authoritative `requested_budget` + `budget_strict_under=true` match the binding cap, `"your ₹300 budget limit"` for inclusive caps, and `"your active budget of ₹299.99"` when metadata is absent (never blindly adds 1 paise; exact `budget: "299.99"` remains in `Technical details`).
- **Direct reload `conversationId` race (caught by Phase 5D.3.1 tests):** `CheckoutContext.tsx` previously initialized `activeUserIdRef` to `null`, so a child `ChatWorkspace` effect setting `conversationId` on direct `/c/:conversationId` load was immediately cleared by the parent `CheckoutProvider` mount effect. Initialized `activeUserIdRef` from `currentUserId`.
- **Uncertain-outcome correlation (superseded & hardened in Part A — see below):** Earlier Phase 5D.3.1 fallback matched `candidates.length === 1` on `(restaurant_id, exact total)` as an interim safeguard. Part A replaced that heuristic with exact zero-migration server-side cryptographic correlation via `GET /api/chat/checkout-status`.

### 3. Abort & Concurrency Evidence

- SSE disconnects cancel the owning producer task with `anyio.CancelScope(shield=True)` in `backend/app/api/chat.py`, closing `McpToolClient` and releasing the DB turn lease cleanly.
- Overlapping turns on the same session are rejected with `409 TURN_CONFLICT` via DB turn leases; duplicate `client_request_id` submissions hit `chat_request_idempotency` (`409 REQUEST_IN_PROGRESS` / `REQUEST_OUTCOME_UNCERTAIN`). No schema changes were required.
- Controlled network failure Scenarios **A–E** (pre-commit failure, post-commit dropped response, interrupted SSE after `order_placed`, simulated restart during uncertain recovery, concurrent unrelated order) are covered in `tests/test_phase5d31_remediation.py` and `frontend/src/tests/phase5d31Remediation.test.tsx`.

---

## Final Checkout Hardening (Part A — Exact Zero-Migration Order Correlation)

- **Removed heuristic matching:** `CheckoutContext.tsx` no longer attributes orders by `(restaurant_id, exact total)` or `candidates.length === 1` on `GET /api/orders`.
- **Write-ahead correlation digest:** `ApprovalGate.evaluate_and_execute()` invokes `on_before_place_order(conversation_id, preview_ref, compute_confirmation_correlation_digest(confirmation_id))` immediately before calling MCP `place_order`, storing an irreversible SHA-256 digest (`twiggy-order-corr:<uuid>`) plus `preview_ref` and `conversation_id` inside `chat_request_idempotency.response_events_json` (with `wrote_mutation = True`). `finalize_request_id()` preserves the internal marker for `preview_ref` enforcement even on completion, while `claim_request_id()` strips it from SSE replays.
- **Read-only correlation endpoint:** `GET /api/chat/checkout-status?client_request_id=<id>&conversation_id=<uuid>&preview_ref=<uuid>` resolves strictly by:
  1. Completed `order_placed` event verified against owned `orders.id`, OR
  2. Constant-time SHA-256 digest comparison (`hmac.compare_digest`) against owned `orders.confirmation_id` (`UNIQUE`), OR
  3. Safe pre-write `not_placed` status (`failed_safe` / error event), OR
  4. `uncertain` (`correlation_source: "none"`, `order: null`) — never guesses.
  - Obsolete Stage 1 `extra_approval_required` events never resume cleared or mismatched previews.
  - Never exposes raw `confirmation_id`, `extra_approval_token`, or vault ciphertext.
- **Mobile & feedback hardening:** `lastCartActivity` clears automatically on `order_placed` and external cart emptying; `Drawer` supports docked non-overlapping footers (`bodyClassName`); Stage 2 high-value mobile sheets surface dietary/allergen disclosures above the fold at `360×800` and `390×844`; held `Enter`/`Space` keys require a fresh key release across Stage 1 → Stage 2; distinct button `key`s prevent React reusing a clicked confirm node as `Check latest status`.
- **Verification:** `tests/test_checkout_correlation.py` (**`3/3` passed**, covering all 10 correlation scenarios incl. unrelated identical order, identical dish/qty, concurrent browser sessions, cross-conversation, multiple identical orders, post-commit drop, pre-commit drop, restart recovery, replay stripping, missing evidence & cross-user isolation); Part A Playwright mobile check verified `allergenVisibleWithoutScroll: true`, `footerOverlapAfterScroll: false`, `overflowX: false`, `activityAfterCheckout: false`.
