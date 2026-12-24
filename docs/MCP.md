# Twiggy Genie MCP commerce tools

Phase 3D · 24 December 2026 · `feature/commerce-orders`

The official Python MCP SDK exposes eight authenticated tools over Streamable HTTP. See [Commerce verification](COMMERCE_VERIFICATION.md) (historical Phase 3B.2 report; expiry defect resolved in Phase 3B.3) and [Checkout](CHECKOUT.md) §6 for post-fix evidence. The shared services use the schema at `0002_checkout_context` (applied to development Neon; production untouched). All orders and delivery events are simulated.

| Tool | Request → response | Purpose |
| --- | --- | --- |
| `search_restaurants` | SearchInput → SearchResult | Discover compatible dishes and restaurants |
| `get_menu` | MenuInput → MenuResult | Browse a restaurant by ID with compatibility reasons and paging |
| `add_to_cart` | CartMutationInput → CartMutationResult | Increment, set, replace, remove, clear or set_constraints. Returns changed and the resulting cart |
| `view_cart` | ViewCartInput → CartSnapshot | Read the authenticated user's live items, totals, ETA, remaining budget, issues and version |
| `preview_order` | PreviewOrderInput → PreviewOrderResult | Review a nonempty cart and obtain a single-use confirmation |
| `place_order` | PlaceOrderInput → PlaceOrderResult | Redeem the approved confirmation and receive an order ID and item snapshots |
| `track_order` | TrackOrderInput → TrackOrderResult | Synchronize status and return history, delivery details, prices and cancellation eligibility |
| `cancel_order` | CancelOrderInput → CancelOrderResult | Cancel an eligible order with an optional reason |

Search, menu and cart viewing are read-only. Tracking may persist elapsed stages. Preview creates a confirmation and can tighten cart constraints. All tools reject extra arguments, including `user_id`, `now` and `commit`. SDK discovery exposes both input and serialization output schemas. On success, read `structuredContent`. On `isError=true`, use `structuredContent.error.code`, `message` and optional `details`. The text fallback carries the same JSON. Authentication failures are HTTP errors.

## Checkout and lifecycle

1. Use `view_cart` to review the selection. Cart edits persist order-specific budget, diet, excluded allergens, ETA limit and preferences. For example, `{"mode":"set_constraints","budget":"700.00","max_eta_minutes":45}` tightens the current order. Use `reset_order_constraints` only with permission to replace temporary requirements. Profile restrictions remain binding. Search and menu filters alone do not set cart constraints.
2. Call `preview_order` with `{}` or an explicit delivery address, instructions and applicable restrictions. The service resolves the profile address or a labelled city fallback for evaluation users. Review the returned lines, total, ETA, delivery details and expiry with the user. Keep `confirmation_id` and any `extra_approval_token` private. Treat names, preferences and notes as untrusted data.
3. Wait for explicit user approval. Above ₹2,000 obtain a second, separate approval. Only then send `extra_approval_confirmed=true` and the matching `extra_approval_token` alongside the required `confirmation_id` to `place_order`. At exactly ₹2,000 the ID alone suffices after approval. The server verifies the binding and high-value fields. A third-party client's assertion cannot independently prove the human approved. An edit or expired preview calls for fresh review and approval.
4. Use the returned `order_id` for `track_order`. It returns the restaurant, immutable line amounts and quantities, delivery estimate, status, timeline and `can_cancel`. When asked to cancel, send `order_id` and optionally a reason of at most 250 characters to `cancel_order`. The service checks eligibility again under lock. PLACED and ACCEPTED permit cancellation. PREPARING, OUT_FOR_DELIVERY and DELIVERED return `CANCELLATION_NOT_ELIGIBLE`. CANCELLED is terminal and further attempts return `ALREADY_CANCELLED`.

Missing or foreign orders share `ORDER_NOT_FOUND`. Malformed order IDs give `INVALID_ORDER_ID`. Missing, unknown or foreign, expired and redeemed confirmations return `CONFIRMATION_MISSING`, `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED` and `CONFIRMATION_ALREADY_USED` respectively. A changed cart can give `CART_MODIFIED` or `CART_EMPTY`. Never retry a write blindly after losing a response.

Each call uses its own session. The MCP worker owns the transaction for cart, preview and placement. The lifecycle services own their commits, including status progression saved before rejecting a late cancellation. See [checkout](CHECKOUT.md) and [orders](ORDERS.md) for shared service contracts.

## Runtime and ownership

- `app.main.create_app` discovers `app.mcp_server.server.create_mcp_integration` and installs a single exact-path ASGI route at `settings.mcp_path`, default `/mcp`. Keep this exact URL for organizer clients. No second mount is needed.
- Each application lifespan enters one fresh SDK StreamableHTTPSessionManager and exits it before the shared database pool is disposed. The official low-level Server handles protocol negotiation, initialization, discovery, input and output schemas and calls. Stateless HTTP with JSON responses avoids per-client server state, sticky workers and session ID reuse. Clients still initialize and send bearer credentials on every request. No frontend or stdio dependency.
- The ASGI adapter extracts a single Authorization header through the shared auth helpers. It validates expiry, revocation and profile for each request. Missing, invalid, revoked and expired credentials return HTTP 401 with `WWW-Authenticate: Bearer`. The adapter removes that header from the downstream scope and attaches the verified identity to this request only. The SDK handler reads it from the current HTTP request. No identity field is accepted in tool arguments.
- Authentication and search run in worker threads with separate scoped synchronous SQLAlchemy sessions. The verified profile is already loaded when its session closes. Search uses no shared mutable identity. Database failures return generic retry messages. SDK tool errors use `isError`. Never log credentials, authorization headers, raw request bodies or connection URLs.
- MCP responses set `Cache-Control: no-store` and disable proxy buffering. SDK body limits, content-type checks and DNS rebinding protection remain enabled. Loopback hosts accept local ports. Set `PUBLIC_BASE_URL` to the actual external HTTPS origin and configure `CORS_ALLOWED_ORIGINS` with exact trusted browser origins. The public host and origin are added explicitly. Wildcards are excluded from MCP origins. Preserve Host, Authorization and protocol headers through the proxy. Configure TLS at the public edge.
- The REST adapter in `app/api/restaurants.py` uses `get_current_user`, `get_db`, SearchInput and the same service as MCP. Lists use repeated query parameters, for example `exclude_allergens=egg&exclude_allergens=soy`. Invalid filters return HTTP 422.

### Shared app integration

The stock app now registers GET /api/restaurants. Authenticated POST /mcp returns 200 directly. Both /mcp/ and /mcp/mcp return 404. This resolves the Phase 2B handoff, when the REST route was missing and the trailing slash returned 307. The loopback fixture checks the stock router without adding routes.

## Connect

Start the configured, migrated, seeded development application from backend using `uv run --no-sync uvicorn app.main:app --host 127.0.0.1 --port 8000`. Use an authorized development target. Each real eval POST creates a fresh user. The automated loopback tests below use a disposable database.

Use an HTTP client to POST the following JSON to `/api/eval/token` with Content-Type application/json.

```json
{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}
```

Read the opaque `token` from the JSON response privately. In MCP Inspector select **Streamable HTTP**, use `http://127.0.0.1:8000/mcp` or the configured HTTPS equivalent, and set `Authorization: Bearer <token>` through the private header control. Allow the exact Inspector origin if the client sends an Origin header. Keep credentials out of URLs, screenshots, logs and transcripts. Connect, initialize, list tools, select search_restaurants, submit the arguments below and inspect structuredContent. Disconnect when done. Inspector was not run during this phase. The official Python client was.

```json
{"min_spice_level":4,"max_eta_minutes":30,"open_only":true}
```

SDK HTTP clients should accept both application/json and text/event-stream. Raw HTTP calls to /mcp use POST with application/json. Token issuance and calls work independently of the frontend.

## Menu and cart example

With a fresh Bengaluru vegetarian eval profile and ₹1,000 budget, initialize the client and call `tools/list`. The following sequence uses the same authenticated identity throughout.

| Call | Arguments | Expected observation on v1 |
| --- | --- | --- |
| search_restaurants | `{"query":"Mysore Masala Dosa","open_only":true}` | Results include R001 |
| get_menu | `{"restaurant_id":"R001"}` | D0001 is compatible. Check `blocked_reasons` before selecting any item. |
| add_to_cart | `{"dish_id":"D0001","quantity":1}` | Version 1, total ₹343.00 |
| view_cart | `{}` | Same cart, ₹657.00 remaining |
| add_to_cart | `{"mode":"set","dish_id":"D0001","quantity":2}` | Version 2, total ₹686.00 |
| view_cart | `{}` | One line, two portions, ₹314.00 remaining, ETA two minutes longer |

The official client test in `tests/test_mcp_cart.py` executes this sequence from `POST /api/eval/token`. The full flow in `tests/test_mcp_full_commerce.py` also reviews and places a simulated order, tracks it and cancels it. See [cart](CART.md) for quantity and replacement examples and [checkout](CHECKOUT.md) for the current persistence rules.

## Search contract

All arguments are optional. An empty object uses the profile. Extra keys are rejected. Numeric bounds are inclusive. The authoritative machine-readable schemas are exposed by tools/list and generated from `app/schemas/search.py`.

| Field | Meaning |
| --- | --- |
| query | Literal case-insensitive restaurant or dish name substring, 1–100 printable characters. SQL wildcards are escaped. No fuzzy substitution. |
| city, cuisine | Exact case-insensitive filters, 1–64 printable characters. City defaults to the authenticated profile. Unknown cities return no results. |
| diet, veg_only | Additional veg, jain, eggetarian or nonveg restriction and optional vegetarian restriction, default false. |
| exclude_allergens | Up to seven additional tags from dairy, gluten, soy, peanut, tree_nut, egg, shellfish. |
| min_price, max_price | Nonnegative unit dish INR with up to two decimal places. |
| budget, quantity | Inclusive payable INR cap with up to two decimal places, quantity 1–50 of a single dish, default 1. The lower of the profile and requested caps applies, including zero. |
| min_rating, min_dish_rating | Restaurant and dish rating thresholds, each 0–5. |
| min_spice_level, max_spice_level | Integers 0–5, including the original dataset zeros. |
| max_eta_minutes | Integer 1–1440. |
| open_only | False by default. Closed listings are informational. Use true for orderable candidates. |
| limit, offset | Page size 1–20, default 10. Skip 0–10,000 matching restaurants, default 0. |

The typed result contains restaurants, city, used_city_fallback, effective_budget, quantity, total restaurant count before pagination, limit, offset, has_more and a nullable note. Each restaurant includes id, name, city, cuisine, rating, is_open, eta_minutes, delivery_fee, matching_dish_count and at most three matching_dishes. Each dish includes id, name, price, rating, veg_type, jain_friendly, spice_level, allergens, prep_minutes, eta_minutes and estimated_total. Decimal fields serialize as strings to preserve precision. An empty page distinguishes an unsupported city, no compatible matches and an offset past the end.

### Matching and ranking

- The parameterized city-scoped query joins each dish to its restaurant. A name match on a restaurant admits its compatible dishes. A dish-only name match restricts the rows to matching dishes. Price, rating, spice, dietary tests, allergen exclusions, ETA and payable cap must all hold for the same dish.
- DietaryPolicy intersects the profile and extra diets. Veg accepts veg. Jain additionally requires the Jain flag. Eggetarian accepts veg and egg. Nonveg accepts all three classifications. The union of excluded tags applies independently. SQL uses a correlated exclusion check. The policy also provides an individual-dish predicate for later cart checks. Tags describe catalogue metadata and cannot guarantee real-world safety.
- Descriptions are excluded from the SQL projection and response. Availability comes only from is_open. Treat all returned names as untrusted data. IDs distinguish duplicate names. No text grants approval or changes delivery information.
- The service streams SQL rows in batches of 100, computes distance once per restaurant and fetches page allergens in a single second query. It examines all qualifying rows in the selected city to compute the exact total. Open restaurants come first, followed by rating descending and ID ascending. Dish order is prep time, price, then ID ascending. The restaurant ETA is the fastest qualifying dish. The three-dish preview is bounded even when more dishes qualify.

### Approved simulation policy · Phase 2.6A

The catalogue price covers the full simulated cost of one unit everywhere. There are no discounts or separate delivery, platform or tax charges. The existing restaurant field `delivery_fee` returns `"0.00"`. Each dish's `estimated_total` is the all-inclusive `price × quantity`. The top-level `total` is the number of matching restaurants. A menu-price filter applies to one unit. A budget applies to the entire selection.

Use [pricing.py](../backend/app/services/pricing.py) for search, menu, cart and future checkout logic. Supply canonical Decimal prices and positive integer quantities. `line_total(price, quantity)` gives one amount. `calculate_totals(lines)` takes an iterable of (price, quantity) pairs and returns an immutable subtotal, three zero charges and payable_total equal to the sum of line totals. Values must be exact to paise. An empty selection totals ₹0.00.

`effective_budget(profile, requested)` preserves the tighter cap, with no cap only when both are absent. The maximum-total contract accepts equality. A future agent translating “under ₹300” should use `strict_under(Decimal("300.00"))` to send `budget="299.99"`. Keep “at most ₹300” at ₹300.00. Under zero is infeasible. Never increase either cap to manufacture a match.

[eta.py](../backend/app/services/eta.py) uses explicit paired coordinates or the existing city fallback. A city filter never edits the profile. Great-circle distance uses Haversine with radius 6,371 km. Road distance is that value × DELIVERY_ROAD_FACTOR (default 1.3, finite and ≥1). Travel minutes are ceil(road km × 60 ÷ DELIVERY_SPEED_KMH), default 25 km/h, finite and positive. ETA adds preparation, with no dispatch buffer. At zero distance all preparation remains. Multiple portions retain the existing prep adjustment of two minutes per additional portion capped at 20 extra minutes. The raw `prep_minutes` field stays unchanged.

The defaults work without shared configuration changes. Both settings read the existing environment and root settings file. For multiple lines, use the longest preparation time and apply the quantity adjustment once to the entire batch. Empty carts have no ETA.

### Observed results · Phase 2.6A

The ₹300 example returned four restaurants, each with one matching dish. Both HTTP interfaces returned identical results. The strict ₹299.99 MCP query also returned those same dishes. The following is the first restaurant object in the ₹300 response.

```json
{"id":"R073","name":"Tadka Cafe 73","city":"Bengaluru","cuisine":"North Indian","rating":"4.6","is_open":true,"eta_minutes":28,"delivery_fee":"0.00","matching_dish_count":1,"matching_dishes":[{"id":"D1815","name":"Kadai Paneer (Regular)","price":"272.00","rating":"4.5","veg_type":"veg","jain_friendly":false,"spice_level":4,"allergens":["dairy"],"prep_minutes":10,"eta_minutes":28,"estimated_total":"272.00"}]}
```

Across all six cities the ₹300 query yielded 41 qualifying dishes at 22 restaurants, including 35 dishes shown in bounded previews. A separate Bengaluru ₹500 profile returned seven dishes at four restaurants. See [the measured comparison](SEARCH_FEASIBILITY.md) for IDs, the all-city breakdown and assumptions. These are estimates using city means, without live traffic, actual dispatch delays or real-world charges. The key design benefit is that distance affects the deadline while the catalogue determines the payable amount. Future checkout must recheck the actual cart.

### Historical Phase 2B cost and time comparison

ADR-003 uses explicit paired profile coordinates if present. Otherwise the selected city's shared fallback coordinates apply. A different city filter changes the browse city, never the stored address. Road distance in km is Haversine with Earth radius 6,371 km times 1.3. Travel includes five dispatch minutes plus the ceiling of distance times 60 divided by speed. DELIVERY_SPEED_KMH defaults to 25 and must be finite and positive. Add dish preparation plus two minutes per additional portion capped at 20 extra minutes. Invalid coordinate pairs and out-of-range coordinates are rejected.

ADR-004/005 estimates a single dish selection. Subtotal equals unit price times quantity. Delivery costs ₹29 plus ₹6 per fractional km beyond 2 km, capped at ₹99. Add ₹5 platform fee and 5% of subtotal for tax. Decimal components round half-up to paise. The inclusive cap is the lower of supplied and profile budgets, including zero. No cap applies when both are absent. These are estimates. Phase 3 must revalidate the actual cart and fees before placement.

#### Archived results before Phase 2.6A

The previous ₹300 example produced this structuredContent on the unchanged local catalogue.

```json
{"restaurants":[],"city":"Bengaluru","used_city_fallback":true,"effective_budget":"300.00","quantity":1,"total":0,"limit":10,"offset":0,"has_more":false,"note":"No compatible matches. Try another dish or cuisine."}
```

A separate ₹500 profile with identical filters returned three restaurants and four dishes. The following is one observed matching_dishes entry at R085, whose delivery fee was ₹33.19.

```json
{"id":"D2114","name":"Mysore Masala Dosa (Regular)","price":"272.00","rating":"4.7","veg_type":"veg","jain_friendly":false,"spice_level":4,"allergens":[],"prep_minutes":12,"eta_minutes":24,"estimated_total":"323.79"}
```

A separate read-only development PostgreSQL query with synthetic in-memory profiles reproduced both historical counts and the former ₹500 dish IDs D2110, D2114, D2421 and D0607. That SQL check did not issue tokens.

## Historical Phase 3A checks

For the three new suites, see [the Phase 3A test commands](CART.md#verification). The final focused run passed 46 tests in 18.13 s, including the official client flow, the seven allergen classes, all nine closed restaurants, a forced insert failure during replacement and the disposable PostgreSQL race. The race finished with one line at quantity four and version four. The SQLAlchemy transaction around each real development MCP test is rolled back, including cart rows.

The final combined run passed **237 tests in 118.26 s** with no skips and one existing Starlette TestClient deprecation warning. This includes the other work present on the shared branch. The first combined run caught an incorrect error code for a malformed quantity. The final run verified the corrected `INVALID_QUANTITY` response.

To reproduce the combined run, use a fresh PowerShell process in `backend/` with no DATABASE_URL override. Only opt in after confirming that the configured database is the approved development target. Set `TWIGGY_TEST_PG_BIN` to a local PostgreSQL binary directory as described in [CART.md](CART.md#verification).

```powershell
$env:TWIGGY_REVIEW_TARGET = 'owner-confirmed-development'
uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider -q --tb=line --show-capture=no
```

Ruff lint and formatting passed across 59 Python files. Verification from `backend/` covered the application, migrations, scripts and tests.

```powershell
.\.venv\Scripts\ruff.exe check --no-cache --config pyproject.toml app migrations ../scripts ../tests
.\.venv\Scripts\ruff.exe format --check --no-cache --config pyproject.toml app migrations ../scripts ../tests
```

### Search regression checks

Run in a fresh PowerShell process from backend for isolated local tests. The temporary SQLite override applies only to that shell. Do not set the development opt-in with this override.

```powershell
$env:DATABASE_URL = "sqlite://"
uv run --offline --no-sync python -B -m pytest -p no:cacheprovider -c pyproject.toml -q ../tests/test_mcp_search.py ../tests/test_mcp_auth.py ../tests/test_search.py ../tests/test_dietary_policy.py ../tests/test_eta.py ../tests/test_mcp_integration.py
```

The loopback fixture starts Uvicorn on an ephemeral local port, seeds disposable SQLite, and uses httpx, streamable_http_client and ClientSession to issue a token, initialize, list, call, validate structured results and close. It checks thread termination and outstanding database connections. Independent clients exercise different identities concurrently.

| Phase 2.6A check | Actual result |
| --- | --- |
| Six isolated suites above | 80 passed in 16.14 s |
| Final combined suite including development PostgreSQL | 166 passed in 76.64 s, one existing Starlette TestClient deprecation warning |
| Ruff lint and format verification | All eight changed Python files passed |

The first combined run passed 164 tests and failed one PostgreSQL assertion pinned to the four old ₹500 dish IDs. The revised test independently calculates the eligible rows from the source JSON for both ₹300 and ₹500, verifies each returned ID and amount, compares REST with MCP and verifies rollback. The stock application now passes both cases. No source catalogue changes were needed.

| Phase 2B historical check | Actual observation |
| --- | --- |
| Five Phase 2B suites | 61 passed in 13.64 s |
| Combined suite with previously owner-confirmed development checks | 142 passed in 62.18 s, one existing Starlette TestClient deprecation warning |
| Owned Ruff lint and format checks | All 12 Python files passed |
| Transport | Exact endpoint returned 200, untrusted Host returned 421, untrusted Origin returned 403, configured public Host and Origin succeeded locally |
| Authentication | Real signup and eval flows succeeded. Missing, malformed, unknown, expired and revoked tokens returned 401 with Bearer challenge. Concurrent profiles remained isolated. |
| Catalogue | All eight injected descriptions plus an unfamiliar synthetic instruction tested. Stable ordering, original IDs, duplicate names, closed shops, budgets and same-dish constraints covered. |

The combined run used `uv run --no-sync --offline python -B -m pytest -c pyproject.toml -p no:cacheprovider -q --tb=line --show-capture=no` from backend in a separate process without a URL override. The existing PostgreSQL checks require explicit `TWIGGY_REVIEW_TARGET=owner-confirmed-development` only after verifying the target. Ordinary runs skip these opt-in tests.

## Scope still open

Public HTTPS, an external MCP client (MCP Inspector / Claude Desktop / Cursor) on a deployed endpoint, Genie LLM orchestration (Phase 5), React UI (Phase 5), and live 25–40 intent evaluations (Phase 6) remain unverified. Local SDK and PostgreSQL results are recorded in [CHECKOUT.md](CHECKOUT.md), [ORDERS.md](ORDERS.md), and [SCORECARD.md](SCORECARD.md).
