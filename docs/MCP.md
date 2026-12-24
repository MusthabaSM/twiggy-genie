# Twiggy Genie MCP and restaurant discovery

Phase 2.6A · 24 December 2026 · feature/auth-mcp

The official Python MCP SDK 1.30.0 serves one working tool, `search_restaurants`. The local HTTP round trip and development catalogue queries passed. A public HTTPS smoke test and deployment remain outstanding.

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

## Tool contract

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

Use [pricing.py](../backend/app/services/pricing.py) as the source for search and future menu, cart, preview and placement logic. Supply canonical Decimal prices and positive integer quantities. `line_total(price, quantity)` gives one amount. `calculate_totals(lines)` takes an iterable of (price, quantity) pairs and returns an immutable subtotal, three zero charges and payable_total equal to the sum of line totals. Values must be exact to paise. An empty selection totals ₹0.00.

`effective_budget(profile, requested)` preserves the tighter cap, with no cap only when both are absent. The maximum-total contract accepts equality. A future agent translating “under ₹300” should use `strict_under(Decimal("300.00"))` to send `budget="299.99"`. Keep “at most ₹300” at ₹300.00. Under zero is infeasible. Never increase either cap to manufacture a match.

[eta.py](../backend/app/services/eta.py) uses explicit paired coordinates or the existing city fallback. A city filter never edits the profile. Great-circle distance uses Haversine with radius 6,371 km. Road distance is that value × DELIVERY_ROAD_FACTOR (default 1.3, finite and ≥1). Travel minutes are ceil(road km × 60 ÷ DELIVERY_SPEED_KMH), default 25 km/h, finite and positive. ETA adds preparation, with no dispatch buffer. At zero distance all preparation remains. Multiple portions retain the existing prep adjustment of two minutes per additional portion capped at 20 extra minutes. The raw `prep_minutes` field stays unchanged.

The defaults work without shared configuration changes. Both settings read the existing environment and root settings file. Gemini can document the optional `DELIVERY_ROAD_FACTOR=1.3` alongside `DELIVERY_SPEED_KMH=25` in .env.example. The SDK's separate tool summary still mentions estimated fees and tax. All such additions are zero. The generated schemas describe the current policy.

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

## Reproducing the checks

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

Only search_restaurants is registered. Future handlers should add an SDK Tool with input and output schemas plus its service adapter through the registration helper. The remaining mandatory tools are get_menu, add_to_cart, view_cart, preview_order, place_order, track_order and cancel_order. No placeholders, checkout behavior or consent logic are exposed. Packaging, HTTPS deployment, external Inspector verification and end-to-end ordering are outside this implementation.
