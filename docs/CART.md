# Menu and cart service contract

Phase 3A · feature/commerce-orders

## Python entry points

Pass a shared SQLAlchemy Session and the authenticated request's `AuthenticatedUser`. User and cart identifiers never come from tool arguments. The menu and cart services reload persisted profile restrictions. A client cannot supply a price, availability flag, dietary classification or version.

| Service | Argument after db and user | Result |
| --- | --- | --- |
| `app.services.menu.get_menu` | `MenuInput` | `MenuResult` with restaurant, filtered items, count, paging, effective budget and fallback indicator |
| `app.services.cart.view_cart` | Optional `ViewCartInput` | `CartSnapshot` for this user, no creation on read |
| `app.services.cart.add_to_cart` | `CartMutationInput` | `CartMutationResult` with `changed` and the complete resulting `cart` |
| `app.services.cart.lock_cart` | Optional keyword `read_only`, default false | Locked ORM Cart or None, scoped to the authenticated owner |
| `app.services.cart.validate_cart` | Takes only a freshly computed server-side CartSnapshot | Raises AppError for live constraint issues. Empty carts are valid for browsing. Checkout must separately reject empty carts. |

### Menu

`restaurant_id` is required. The menu retains original IDs and orders by dish ID. The v1 menu has 25 dishes per shop. The response contains at most 25 items. Use `limit` and `offset` for paging. `query` is a literal case-insensitive dish substring. `diet`, `veg_only`, `exclude_allergens` and `max_price` narrow the results. Profile conflicts are visible with `blocked_reasons` unless `compatible_only` is true. Compatibility includes the cost of one portion. Restaurant ETA is the quickest compatible choice across the filtered menu before paging.

Closed or out-of-city shops can be browsed. Ordering is blocked and delivery estimates are null. Catalogue descriptions are omitted from selection and output. Names are untrusted display data. A zero spice value is retained. Duplicate names can represent distinct dishes with different prices and preparation times.

### Editing

| Mode | Example arguments | Effect |
| --- | --- | --- |
| increment, default | `{"dish_id":"D0001"}` | Add one portion or increase an existing line. A positive quantity adds that many. |
| set | `{"mode":"set","dish_id":"D0001","quantity":2}` | Set the exact quantity, creating the line if needed. |
| replace | `{"mode":"replace","replace_dish_id":"D0079","dish_id":"D0076"}` | Swap one Hyderabad paneer dish for a milder one. Move the original count unless a positive replacement quantity is supplied. Merge with an existing destination line. |
| remove | `{"mode":"remove","dish_id":"D0001"}` | Delete the whole line. A zero quantity in set or increment also removes it. |
| clear | `{"mode":"clear"}` | Remove every line and release the restaurant binding. |

Quantities must be JSON integers. The service rejects negatives, count overflow, totals outside the checkout money column, invalid combinations and unknown dishes. An optional `restaurant_id` checks the dish's actual shop. A nonempty cart cannot switch restaurants by adding or replacing. On `CROSS_RESTAURANT_CART`, show the active restaurant from the error details, ask for a decision and only clear if authorized. Clearing and adding from another restaurant are separate calls. An increment is unsafe to replay blindly after a connection failure. Read the cart first.

## Restrictions, prices and ETA

- The full proposed contents are checked before writes. Diets are intersected and exclusions combined with `DietaryPolicy`. Jain requires the catalogue flag on a vegetarian dish. Egg as an allergen is independent of the dish type. Tags describe catalogue data only.
- The lower of profile and requested budgets applies, including zero. Equality passes. Since migration `0002_checkout_context`, order-specific constraints (`budget`, `diet`, `exclude_allergens`, `max_eta_minutes`, `preferences`) **persist on `carts.constraint_*`** across calls so omitted constraints remain active during subsequent edits and views without repeating them. Default merges tighten only (lower budget, stricter diet, unioned allergens, shorter deadline); pass `reset_order_constraints=True` (for example with `mode="set_constraints"`) to explicitly replace temporary order constraints while keeping profile restrictions strictly authoritative. Changing constraints bumps `Cart.version` and invalidates prior previews. Clearing the cart, removing the last item, or completing checkout resets all five columns to `NULL`. `view_cart` remains read-only and overlays optional stricter filters without mutating the database.
- Views reprice all lines and report live `constraint_issues`, including closures, location conflicts, incompatible dishes and overspend. A negative remaining budget shows the shortfall. Removal and clearing remain possible when other items are blocked. An empty cart has zero totals, no restaurant and no ETA.
- Prices use Decimal throughout and serialize as decimal strings. Each line is unit price times quantity. Delivery, platform and tax additions are 0.00. The total equals the subtotal. Budget failures include `projected_total`, `budget` and `over_by`.
- Prepare dishes in parallel. Take the maximum prep time, add `min(20, 2 * (total_quantity - 1))` and add one trip. Shared defaults use Haversine distance times 1.3 at 25 km/h, rounded up to whole travel minutes, with no dispatch buffer. A single line matches search for the same quantity and location. City-only profiles use the shared fallback.

## Transaction and checkout handoff

The caller owns one transaction around each command. Services flush writes and never commit. The MCP worker uses a fresh session and `db.begin()`, returning after successful commit. Roll back the whole command on exceptions. A REST dependency that already started a transaction during authentication should finish that transaction explicitly. Optional REST routes for menu and cart are owned by the shared router maintainer.

PostgreSQL writers select the owner's cart `FOR UPDATE`. If it is absent, they lock the user row, then recheck the cart under READ COMMITTED. The first successful edit creates version 1. Before creation the virtual snapshot has a null cart ID and version 0. Readers take a shared parent lock. The unique owner constraint and composite line primary key backstop the service. Deleted lines flush before unbinding the shop. A new or rebound parent flushes before new lines to satisfy composite foreign keys.

Every effective edit explicitly advances the parent version once and updates its timestamp, including child-only changes and replacements. Clearing preserves the parent ID. No-op sets, absent-line removals and clearing an empty cart leave the version alone. Failed validation leaves existing rows untouched. A failed flush rolls back with its surrounding transaction.

For Phase 3B, lock in order **Cart → OrderConfirmation → Order**. Take the exclusive cart lock first, recompute and validate the user's nonempty cart in the same transaction, and compare the confirmation's owner, cart ID and cart version with the locked cart. Even restoring identical contents leaves older versions stale. No confirmation rows are rewritten by cart edits. Enforcing that comparison at redemption belongs to checkout. Profile or catalogue changes do not bump the cart version, so recheck constraints, current amounts and snapshot details there as well.

## Verification

Run from `backend/` in a fresh PowerShell process. The local PostgreSQL binary directory is optional. Omit its assignment to skip the concurrent test.

```powershell
$env:DATABASE_URL = 'sqlite://'
$env:TWIGGY_TEST_PG_BIN = Split-Path (Get-Command initdb.exe).Source
uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider -q ../tests/test_menu_cart.py ../tests/test_cart_guardrails.py ../tests/test_mcp_cart.py
```

If PostgreSQL is outside PATH, assign its local bin directory directly. The concurrency test starts and stops a fresh loopback cluster under pytest's temporary directory, creates the ORM schema, seeds v1 and commits in two independent sessions. It never uses the configured application database. SQLite exercises constraints and rollback but does not provide PostgreSQL row locking. Shared development checks in `test_mcp_postgres.py` run only with the separate explicit opt-in documented in [MCP.md](MCP.md). Those checks serialize savepoints, roll back the outer transaction and compare before and after counts.

The concurrent test covers two simultaneous first additions and two further increments. Mixed checkout and edit races, load testing, and concurrent changes to profile or catalogue allergen links remain unverified. All writers must follow the parent locking protocol.
