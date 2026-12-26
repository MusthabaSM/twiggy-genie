# Twiggy Genie — Order Lifecycle, Tracking & Cancellation

**Phase:** 3C (verified Phase 3D) · **Branch:** `feature/commerce-orders`  
**Status:** Service layer, authenticated REST endpoints, and MCP `track_order` / `cancel_order` registration complete; CodeRabbit Phase 3D added `populate_existing=True` refresh on locked order rows.

---

## 1. Lifecycle & Simulation Policy

Authoritative state lives strictly in PostgreSQL (`orders`, `order_items`, `order_status_history`) — zero background threads, infinite loops, sleeps, or in-memory timers (fully compatible with Vercel serverless execution).

```text
PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED
   │          │
   └────┬─────┘
        ▼
    CANCELLED  (terminal)
```

| Stage | Elapsed seconds from `Order.created_at` | Env Variable | Cancellable? | Terminal? |
|---|---:|---|---|---|
| `PLACED` | `0 .. <30` | *(fixed origin)* | Yes | No |
| `ACCEPTED` | `30 .. <90` | `ORDER_STAGE_SECONDS_ACCEPTED` | Yes | No |
| `PREPARING` | `90 .. <180` | `ORDER_STAGE_SECONDS_PREPARING` | No | No |
| `OUT_FOR_DELIVERY` | `180 .. <300` | `ORDER_STAGE_SECONDS_OUT_FOR_DELIVERY` | No | No |
| `DELIVERED` | `>= 300` | `ORDER_STAGE_SECONDS_DELIVERED` | No | **Yes** |
| `CANCELLED` | *(explicit action)* | — | Already cancelled | **Yes** |

- Thresholds are validated strictly increasing in `app.core.config.Settings`.
- Progression is **monotonic forward-only**: status never regresses even if clocks jitter.
- Delayed tracking inserts missing intermediate `order_status_history` rows with deterministic stage timestamps clamped `<= now`.
- Duplicate `(order_id, status)` rows are prevented idempotently (`ON CONFLICT DO NOTHING` on PostgreSQL; savepoint-guarded insert on SQLite) alongside the table's unique constraint.
- Timeline sorting uses `(TIMELINE_SORT_RANK, created_at)` so tied timestamps remain deterministic.

---

## 2. Clock & Transaction Behavior

- On **PostgreSQL**, `get_database_now(db)` evaluates `SELECT clock_timestamp()` (**not** `now()` / `transaction_timestamp()`), **after** acquiring `SELECT ... FOR UPDATE` on the `orders` row. This guarantees cancellation eligibility reflects the actual wall-clock moment after waiting on any row lock.
- On **SQLite** (unit tests), `get_database_now(db)` reads `CURRENT_TIMESTAMP` normalized to UTC.
- Services accept an optional `now: datetime | None = None` parameter solely for deterministic zero-sleep unit tests (never exposed on REST or MCP schemas).
- Ownership is enforced in every lookup (`WHERE id = :order_id AND user_id = :auth_user_id`). Missing orders and other users' orders return identical HTTP `404 ORDER_NOT_FOUND`.
- Existing PostgreSQL triggers (`immutable_lines`, `immutable_totals`) continue blocking edits/deletes on `order_items` and financial/identity columns on `orders`, while permitting `status` and `cancelled_at` transitions.

---

## 3. Authenticated REST Endpoints

All endpoints require `Authorization: Bearer <token>` (shared `get_current_user` dependency):

- `GET /api/orders` → `OrderListResponse` (`orders`, `total`)
- `GET /api/orders/{order_id}` → `TrackOrderResult`
- `POST /api/orders/{order_id}/cancel` (optional body `{"reason": "..."}`) → `CancelOrderResult`

**Estimate note (updated Phase 3B / `0002_checkout_context`):** Orders placed through `place_order` store immutable `delivery_lat`, `delivery_lng`, `delivery_uses_fallback`, `estimated_eta_minutes`, `special_instructions`, and `preferences_snapshot` columns protected by the expanded `immutable_totals` / `immutable_orders_UPDATE` trigger. `track_order` consumes those stored checkout snapshots directly so later profile or catalogue edits never alter historical orders. Legacy rows created before `0002_checkout_context` (`estimated_eta_minutes IS NULL`) fall back dynamically to `app.services.eta` and current `dishes.prep_minutes` with an explicit legacy note.

---

## 4. Exact MCP Integration Contract for Codex

Codex is the sole writer of `backend/app/mcp_server/server.py`. Register `track_order` and `cancel_order` by calling the exact same service functions as REST:

### Module & Functions (`backend/app/services/orders.py`)

```python
from app.services.orders import track_order, cancel_order
from app.schemas.orders import TrackOrderResult, CancelOrderResult
```

- **`track_order(db: Session, user: AuthenticatedUser, order_id: str | UUID, *, now: datetime | None = None, commit: bool = True) -> TrackOrderResult`**
  - Required args: `db` (fresh `SessionLocal()`), `user` (from `scope["twiggy.identity"]`), `order_id` (`str` UUID — never pass `user_id` from tool args).
  - Transaction ownership: `commit=True` commits forward status progression inside the call.
- **`cancel_order(db: Session, user: AuthenticatedUser, order_id: str | UUID, *, reason: str | None = None, now: datetime | None = None, commit: bool = True) -> CancelOrderResult`**
  - Required args: `db`, `user`, `order_id`; optional `reason` (`<= 250` chars).
  - Transaction ownership: `commit=True` commits atomic cancellation (or stale status catch-up when rejecting ineligible cancellation).

### Error Codes (`AppError`)

| Code | HTTP Status | When Raised |
|---|---:|---|
| `INVALID_ORDER_ID` | `422` | `order_id` is not a valid UUID |
| `ORDER_NOT_FOUND` | `404` | Order missing or owned by another user |
| `CANCELLATION_NOT_ELIGIBLE` | `409` | Effective status is `PREPARING`, `OUT_FOR_DELIVERY`, or `DELIVERED` |
| `ALREADY_CANCELLED` | `409` | Order is already `CANCELLED` (includes `details.already_cancelled=True`, original `cancelled_at`, `refund_note`) |

---

## 5. Phase 3B Checkout Integration Contract

```python
from app.services.orders import record_initial_order_status

# Inside Phase 3B place_order's single atomic transaction (after inserting Order + OrderItems):
record_initial_order_status(db, order, reason=None, occurred_at=db_now)
# Does NOT commit — caller owns commit/rollback of Order + OrderItems + history + confirmation redemption + cart clear.
```

---

## 6. Concurrency Verification & Remaining Limitations

- Single-connection rollback check passed on dev Neon (`0002_checkout_context`), and Codex's disposable PostgreSQL 18 multi-session suite (`tests/test_order_concurrency.py`) verified: cancel crossing `PREPARING` boundary (`CANCELLATION_NOT_ELIGIBLE`), track during cancel (monotonic timeline), simultaneous cancellations (1 winner + `ALREADY_CANCELLED`), and cross-user isolation (`ORDER_NOT_FOUND`).
- CodeRabbit Phase 3D hardening added `.execution_options(populate_existing=True)` on `_load_owned_order` so `list_orders`, `track_order`, and `cancel_order` always refresh stale identity-map rows after acquiring `FOR UPDATE`.

---

## 7. Phase 5D.4 Frontend Orders, Live Tracking & Cancellation Workspace

- **Lazy-loaded routes (`frontend/src/app/AppRouter.tsx`):**
  - `/orders` → `OrdersPage.tsx` (`Active orders` & `Previous orders`, latest-first, single `/api/orders` poll only while active orders exist, skeleton/empty/error states, `Cancel order` button strictly gated on `order.can_cancel`).
  - `/orders/:orderId` → `OrderDetailPage.tsx` (immutable checkout snapshot: restaurant/cuisine, historical dish names × qty × unit price = line total, subtotal, delivery fee, platform & taxes, final payable total, delivery address, preferences snapshot, special instructions, two-step approval badge, authoritative ETA, reached-only vertical progress timeline — zero fabricated future timestamps, simulated-order disclosure).
- **Single-resource polling (`useOrderPolling.ts`):** non-overlapping in-flight guard, pauses when `document.hidden`, refreshes immediately on visibility return, stops on `DELIVERED`/`CANCELLED` or `401`/`404`, aborts on route change/logout/unmount, bounded exponential backoff (`5s → 30s`), monotonic sequence guard against stale overwrites. Clearly labeled **"Automatic status refresh"** (not pushed tracking).
- **Cancellation dialog (`CancelOrderDialog.tsx`):** responsive desktop drawer / mobile bottom sheet, optional reason (`<= 250` chars with counter), `Keep order` / `Confirm cancellation`, handles `CANCELLATION_NOT_ELIGIBLE`, `ALREADY_CANCELLED`, `ORDER_NOT_FOUND`, `INVALID_ORDER_ID`, auth expiry, and network drop (pauses without blind retry). Zero fabricated refund amounts.
- **Checkout & Genie integration:** `CheckoutSheet` success screen offers **Track order** and **Continue exploring** (plus **Track order** on confirmed recovery matches); `orchestrator.py` persists UI-safe `placed_order` and `tracked_order` summaries in `chat_messages.structured_payload`; `constraints.py` recognizes `"Track my latest order."`, `"Has the restaurant accepted it?"`, `"Can I still cancel it?"` (read-only!), `"What happened to my previous order?"`, and affirmative `"Cancel my latest order."` while asking clarification when no active order ID is bound.
- **Verification:** `21/21` Playwright screenshots across `7` viewports (fast-stage isolated temp SQLite backend with zero public test-clock endpoints, observing real server-driven `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, mobile cancel, mixed history, cross-user `404`, network recovery, zero page/overflow/secret errors), `5/5` `phase5d4Orders.test.tsx`, `2/2` `test_phase5d4_orders_integration.py`.
