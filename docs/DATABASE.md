# Database handoff & migration history

24 December 2026 · PostgreSQL on Neon · Current head: **`0002_checkout_context`** (`down_revision = "0001_commerce"`)

## Migration history

- **`0001_commerce`** (Phase 1): Initial 14 application tables + `alembic_version` + 2 snapshot-protection triggers (`immutable_lines` on `order_items`, `immutable_totals` on `orders`). Seeded **120** restaurants, **3,000** dishes, **7** allergens, **3,133** dish-allergen links (idempotent reseed inserted 0).
- **`0002_checkout_context`** (Phase 3B, applied to dev Neon in Phase 3D): Forward-only additive nullable columns:
  - `carts`: `constraint_budget`, `constraint_diet`, `constraint_excluded_allergens` (`JSON`), `constraint_max_eta_minutes`, `constraint_preferences` (`String(250)`).
  - `order_confirmations`: `delivery_lat`, `delivery_lng`, `delivery_uses_fallback`, `estimated_eta_minutes`, `items_snapshot` (`JSON`), `constraints_snapshot` (`JSON`), `extra_approval_token_hash` (`String(64)`).
  - `orders`: `delivery_lat`, `delivery_lng`, `delivery_uses_fallback`, `estimated_eta_minutes`, `special_instructions` (`String(250)`), `preferences_snapshot` (`String(250)`).
  - Expanded `immutable_totals` / `immutable_orders_UPDATE` triggers protect all new `orders` snapshot columns while continuing to allow `status` and `cancelled_at` lifecycle updates.
  - Note (CodeRabbit Phase 3D): On SQLite, `batch_alter_table` rebuilds populated tables; empty SQLite test DBs and PostgreSQL in-place `ALTER TABLE` upgrades work cleanly. Development Neon upgraded cleanly (`0001_commerce` → `0002_checkout_context (head)`, `alembic check` clean, catalogue counts unchanged, 0 user/order rows). Production remains untouched.

The owner confirmed the root configuration points to their development database. The shared synchronous engine used psycopg 3 and had no process-level database URL override. A read-only preflight before Phase 1 found zero existing tables; a read-only preflight before Phase 3D confirmed `0001_commerce` with exact catalogue counts (`120 / 3,000 / 7 / 3,133`) and zero user/order rows.

## Reproduction

Run in PowerShell from the repository root with the shared uv environment already synchronized. Confirm the configured branch before any online operation. An application environment label alone cannot identify a database branch. The CLI uses whichever target the shared settings resolve.

```powershell
Set-Location backend
$python = ".\.venv\Scripts\python.exe"
& $python -B -m pytest -c pyproject.toml -p no:cacheprovider -q ../tests/test_database.py ../tests/test_dataset_integrity.py
& $python -B -m alembic upgrade head
& $python -B -m alembic current
& $python -B -m alembic check
& $python -B ../scripts/seed_database.py
& $python -B ../scripts/seed_database.py
```

Stop on any failure. Use `alembic upgrade head --sql` for offline PostgreSQL SQL rendering. Alembic imports all models on the shared Base. Online migrations use the shared engine and no URL in the ini file. The initial revision refuses destructive downgrade. Use reviewed forward migrations for changes.

## Seed evidence

| Relation | First inserts | Second inserts | Committed rows |
|---|---:|---:|---:|
| restaurants | 120 | 0 | 120 |
| dishes | 3,000 | 0 | 3,000 |
| allergens | 7 | 0 | 7 |
| dish_allergens | 3,133 | 0 | 3,133 |

Both runs and the subsequent read-only query found 120 menus of 25 dishes, 111 open and 9 closed restaurants, 768 Jain-friendly dishes, 430 spice-zero dishes and zero orphan dishes. Each seed verified all four complete row sets against the approved JSON, including IDs R001–R120 and D0001–D3000, prices, ratings, descriptions, coordinates and availability. Both runs exited 0.

The CLI opens a fresh SessionLocal. The service reads only restaurants.json and dishes.json under the configured repository-relative dataset directory. It verifies canonical Phase 0 fingerprints, parses fractional values as Decimal for storage, and normalizes allergen lists. It never loads intents. PostgreSQL takes a SHARE ROW EXCLUSIVE lock on the four catalogue tables for one transaction. Reads remain possible. Other writers wait. At this size comparing all rows in memory is practical. Only missing rows are inserted. Changed or extra records abort the transaction without overwriting data. A deliberate catalogue change, including a changed availability flag, requires review before reseeding. No user or order table is written.

## Relationships and constraints

- **Identity** — users have UUID keys, unique optional email and required credentials for non-eval accounts. user_profiles shares the user key, supports veg, jain, eggetarian and nonveg, nonnegative optional budgets and paired optional coordinates for city-only profiles. auth_tokens implements ADR-012 storage for unique 64-character digests, owner, expiry and revocation. Future auth code must hash tokens before persistence and normalize email.
- **Catalogue** — restaurants own dishes. IDs are strings with length and prefix checks. Exact v1 membership comes from seed verification. Duplicate names remain valid. Prices and preparation times are positive. Spice 0–5 preserves the documented data discrepancy. Jain implies veg. allergens links to dishes and users through dish_allergens and user_allergens with composite primary keys. Treat descriptions as untrusted data.
- **Carts** — carts.user_id is unique. An empty cart may have no restaurant. Composite foreign keys on cart_items bind a dish and cart to the same restaurant. Each cart/dish pair occurs once with positive quantity. Remove a line at zero. SQLAlchemy versions cart row updates. Item-only writes must also update the parent cart in the same transaction to advance its version.
- **Preview and placement** — order_confirmations references the cart and owner together and records version, restaurant, delivery address, total, expiry, optional instructions and redemption. Extra approval is required strictly above ₹2,000. orders references the confirmation, owner, restaurant and total together. Unique confirmation_id prevents two orders per preview. Store timestamps with time zones and amounts in exact NUMERIC(14,2) rupees. Fee components must sum to the recorded total.
- **History** — order_items holds dish name, unit price and quantity for each order/dish pair. Triggers block line edits and deletion and protect order financial and identity fields from updates. order_status_history permits one event per order and status, including CANCELLED. Cancellation timestamp and cancelled status must agree.

Indexes cover restaurant search (city, cuisine, is_open, rating), menus (restaurant_id, veg_type, price), preview versions (cart_id, cart_version), user orders (user_id, created_at), timelines (order_id, created_at) and token ownership. Composite unique keys also support ownership and restaurant foreign keys.

## Verification and limits

Five database tests passed in 2.96 seconds. The combined run passed 18 tests in 3.78 seconds. Ruff passed on the owned Python files. Database tests run the migration against a fresh SQLite memory database with foreign keys enabled. They check schema parity, duplicate and foreign-key rejection, allergens, price, spice and Jain checks, cart ownership, restaurant consistency, approval, confirmation uniqueness, snapshot protection, repeat seed and rollback. No negative tests ran on persistent Neon data.

An initial rollback test failed because Alembic inspection left an outer transaction open in the test fixture. A session commit did not independently persist the pre-existing sentinel. Ending that outer transaction before the test restored the intended boundary. The regression proves that a conflict after restaurant insertion rolls back new shops and preserves the pre-existing allergen.

This verifies COMM-01 on development Neon. SQLite tests do not establish PostgreSQL concurrency behavior. The PostgreSQL triggers were verified as installed, not exercised with application orders. Future services must scope reads by owner, recheck live restrictions, lock the cart and conditionally redeem an unexpired preview once, compare version and address, enforce the ten-minute TTL and explicit consent, validate line sums, prevent later line additions and enforce terminal lifecycle transitions. Database constraints alone cannot prove human consent. No API or agent behavior was exercised.
