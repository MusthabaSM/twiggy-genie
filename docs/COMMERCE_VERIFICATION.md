# Phase 3B.2 commerce verification

24 December 2026 · `feature/commerce-orders` · local verification

**Historical Phase 3B.2 report — release blocker RESOLVED in Phase 3B.3 / verified in Phase 3D.** The pre-fix lock-wait expiry defect below is retained as historical evidence; see [CHECKOUT.md](CHECKOUT.md) §6 for the materialized `clock_timestamp()` CTE fix and Phase 3D full-suite verification (`280/280` passed, zero skips, after migrating dev Neon to `0002_checkout_context`).

| Verification | Result |
| --- | --- |
| Full isolated suite, 280 collected | 269 passed, 3 failed, 8 skipped in 131.05 s |
| Three new SDK suites | 18 passed, including the entire flow on both database engines |
| Two new PostgreSQL concurrency suites | 10 passed, 3 failed on the same expiry defect |
| Development opt-ins | 8 skipped across auth, MCP, orders and Phase 1 integration |
| Ruff | Lint passed and 71 Python files passed format verification |
| Warning | Existing Starlette TestClient deprecation for httpx |

The suite counts overlap. The aggregate includes the SDK and concurrency tests. An earlier SQLite placement returned TOOL_UNAVAILABLE during concurrent service edits. After the shared redemption implementation changed, the separate-session reproduction and full SQLite HTTP flow passed. The three remaining failures were reproduced on PostgreSQL.

## Official MCP client

The first deployment-independent check passed 19 tests across search, cart and order suites with six registered tools. Tracking and cancellation used seeded simulated orders with real catalogue data. After the shared checkout contracts arrived, `ClientSession.initialize()` and `list_tools()` over Streamable HTTP returned this exact ordered list.

```json
["search_restaurants","get_menu","add_to_cart","view_cart","preview_order","place_order","track_order","cancel_order"]
```

All tools have typed input and output schemas. The tests check closed input objects and exclude caller-controlled identity, clock and commit flags. The lifecycle services run in a dedicated session with service-owned commits. Checkout and cart commands use a caller-owned transaction. No checkout logic is duplicated in MCP.

The full flow uses a fresh eval token from `POST /api/eval/token`, Uvicorn on loopback, the official Python SDK and the application’s actual `/mcp` route. It runs on both isolated SQLite and migrated disposable PostgreSQL. No external payments, public HTTPS endpoint, real customer or LLM are involved.

| Operation | Evidence checked |
| --- | --- |
| Search and menu | Bengaluru vegetarian profile, R001, compatible D0001 |
| Add and view | Two portions, ₹686 total, tighter ₹700 order cap persisted across requests |
| Preview | Matched version, ETA and cart ID, ₹14 remaining, city fallback, unspent confirmation, no order |
| Approval and placement | Test fixture explicitly approves the reviewed selection. Exactly one order, matching item snapshot, PLACED event and redeemed confirmation |
| Track and cancel | Matching quantities, totals, instructions and ETA. Cancellable order becomes CANCELLED with one event |
| Retry and final state | Confirmation reuse and repeated cancellation rejected. Empty cart, next version, cleared temporary constraints |

Approval in these tests is simulated. The server can check the confirmation binding, the second approval flag and the matching token. It cannot independently establish that a human granted consent to an arbitrary client.

## Guardrail evidence

- The SDK checks missing, malformed, foreign, stale, expired and reused confirmations, changed address, empty cart, invalid arguments, and attempted identity, clock and commit overrides. A foreign order produces the same error code and message as an unknown order.
- A quantity change and an atomic replacement with milder paneer each invalidate the previous preview. New placement uses the replacement quantity. Invalid budget or ETA previews leave the cart unchanged.
- Dietary and allergen exclusions, restaurant closure and spending caps are enforced. The SDK changes profile diet, allergen links, address or budget in the isolated database after preview and verifies rejected checkout leaves the confirmation unspent. The diet fixture uses D0001, since D0010 is already Jain-friendly.
- Exact v1 prices for D0001, D0005 and D0009 allow ₹2,000 with quantities 2, 3 and 2 and ₹2,001 with quantities 1, 5 and 1. The latter requires separate approval. The SDK tests a missing flag, missing token and a token belonging to another preview. Successful placement consumes the confirmation once.
- PLACED and ACCEPTED allow cancellation. PREPARING, OUT_FOR_DELIVERY and DELIVERED reject it and retain the elapsed stages. CANCELLED stays terminal. Repeating the request preserves the first reason and adds no event.

## PostgreSQL races

The test fixture creates a private SCRAM-authenticated loopback cluster using PostgreSQL 18 tools and an ephemeral port. Alembic runs against the supplied temporary connection, including the shared checkout migration and snapshot triggers. Independent worker sessions verify distinct backend PIDs at a barrier. Lock timing tests observe the blocking PID in PostgreSQL before the deadline and release the lock only after the database clock reaches the deadline. They use the actual database clock throughout.

| Case | Observed result |
| --- | --- |
| A. Same confirmation twice | One purchase, one CONFIRMATION_ALREADY_USED, no duplicate items or events. Snapshot update attempts rejected by both triggers |
| B. Checkout and increment | Consistent serialized outcome. The test accepts only the original approved purchase followed by a new cart line, or a stale-preview rejection with both portions still in the cart |
| C. Two concurrent previews | Distinct IDs on the same version. Only one purchase from that cart |
| D. Expiry while blocked | Cart and confirmation locks passed. Profile, dish and restaurant waits failed |
| E. Tracking during cancellation | Monotonic timeline ending in CANCELLED. Independently, a cancellation blocked until PREPARING was rejected |
| F. Simultaneous cancellations | One successful event. The losing request received ALREADY_CANCELLED with the original reason |
| G. Independent owners | Separate carts and checkouts. Foreign confirmations, tracking and cancellation were denied |

### High severity · expired checkout after secondary lock waits

In [place_order](../backend/app/services/checkout.py), the service reads `db_now` after taking the cart and confirmation locks. It then calls `compute_locked_cart_context`, which can wait for shared profile, dish and restaurant locks. The conditional UPDATE in [redeem_confirmation_once](../backend/app/services/confirmation.py) compares expiry to the earlier timestamp supplied by the caller. An order can therefore be recorded using a time from before the wait.

**Reproduction** — From `backend/` in a fresh PowerShell process, use the installed PostgreSQL bin directory. Only the disposable test cluster receives migrations and independent commits.

```powershell
$env:DATABASE_URL = 'sqlite://'
$env:TWIGGY_TEST_PG_BIN = 'C:\Program Files\PostgreSQL\18\bin'
uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider --tb=line --show-capture=no -v ../tests/test_checkout_postgres.py::test_expiration_while_waiting_for_lock
```

The test creates a real preview and sets its expiry two seconds ahead in the private cluster. A second transaction holds the selected row while a placement worker is demonstrably blocked. After the deadline, a fresh reader verifies whether the confirmation was consumed, an order and item were committed, PLACED was recorded and the cart was cleared. The required outcome in every case is CONFIRMATION_EXPIRED with no redemption or order and the original cart intact.

The profile, dish and restaurant variants each committed a simulated order with its item and PLACED history, marked the confirmation redeemed and emptied the cart. The cart and confirmation variants each returned CONFIRMATION_EXPIRED and preserved the cart.

**Gemini handoff** — Use a fresh database wall-clock value at conditional redemption after all potentially blocking reads. Evaluate expiry at the update and use the actual successful redemption time consistently for the order, history and cart update. Keep lock order and single-use checks. Rerun the five cases above and the combined suite. Checkout, confirmation, migrations and shared lifecycle code were left to their owner.

## Reproduction and scope

Use the same isolated environment above. No development opt-in is needed for these races.

```powershell
uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider -q --tb=line --show-capture=no
.\.venv\Scripts\ruff.exe check --config pyproject.toml --no-cache app migrations ../scripts ../tests
.\.venv\Scripts\ruff.exe format --config pyproject.toml --no-cache --check app migrations ../scripts ../tests
```

The existing 237-test baseline preceded checkout integration. The current isolated run includes concurrent work on the branch. Development-only checks are excluded because this phase uses private databases. No shared database migration, deployment, public client test, load test or hosted evaluation was performed.
