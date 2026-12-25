# Twiggy Genie — Production HTTPS & MCP Smoke Test Report

**Phase:** 3E · **Date:** 2026-12-24 · **Branch:** `feature/genie-agent` (deployed code from `main` at `066a5a7`)
**Production URL:** `https://twiggy-genie-seven-delta.vercel.app`
**MCP Endpoint:** `https://twiggy-genie-seven-delta.vercel.app/mcp`
**Client:** `httpx.AsyncClient(follow_redirects=False)` + official Python MCP SDK (`mcp==1.30.0`, `streamable_http_client`, `ClientSession`)
**Scope:** External read-only HTTPS smoke verification (`POST /api/eval/token` created one isolated eval user; token held strictly in memory and never printed; **zero** cart writes, orders, direct DB access, or destructive calls).

---

## 1. Summary Results

| # | Check | HTTP / MCP Outcome | Latency (ms) | Verified Details |
|---|---|---|---|---|
| 1 | `GET /health` | HTTP **`200`** | `837.3` | `status="ok"`, `service="Twiggy Genie API"`, `environment="production"`, `X-Request-ID` present |
| 2 | `GET /ready` | HTTP **`200`** | `7736.2` | `status="ready"`, `database="connected"`, `catalogue="ready"`, `X-Request-ID` present (includes Neon cold wake) |
| 3a | Unauth `POST /mcp` | HTTP **`401`** | `489.4` | `WWW-Authenticate: Bearer`, `application/json`, `is_html=false`, `Location=null`, `error.code="UNAUTHENTICATED"` (no Vercel login wall, no `307`, no `421`) |
| 3b | Unauth `POST /mcp/` | HTTP **`404`** | `266.8` | `application/json`, `Location=null` (no trailing-slash redirect) |
| 3c | Invalid Bearer `POST /mcp` | HTTP **`401`** | `1506.8` | `WWW-Authenticate: Bearer`, `error.code="UNAUTHENTICATED"` |
| 4 | `POST /api/eval/token` | HTTP **`200`** | `2194.6` | Exact single key `["token"]`, 43-char opaque token (kept in memory only) |
| 5a | `GET /api/profile` | HTTP **`200`** | `1528.5` | `is_eval=true`, `city="Bengaluru"`, `diet="veg"`, `allergens=["peanut"]`, `default_budget="300.00"`, `uses_fallback_coordinates=true` |
| 5b | `GET /api/restaurants` (REST parity) | HTTP **`200`** | `3838.1` | `total=4`, `dish_ids=["D1815", "D2114", "D2421", "D0618"]` |
| 6 | MCP `initialize` | OK (Streamable HTTP) | `1558.3` | `protocol_version="2025-11-25"`, `server_name="twiggy-genie"`, `has_tools_capability=true`, `stateless=true` (`session_id=None`) |
| 7 | MCP `tools/list` | OK (`8/8` exact match) | `3065.9` | Exact 8 mandatory names; every tool has `additionalProperties: false`, zero forbidden args (`user_id`/`now`/`commit`), typed `outputSchema` (`type="object"`) |
| 8a | MCP `search_restaurants` | `isError=false` | `3852.9` | 4 qualifying dishes across 4 open Bengaluru restaurants; **exact match to REST and local baseline** |
| 8b | MCP `get_menu` (`R073`) | `isError=false` | `3404.1` | `is_open=true`, `total_dishes=25`, `returned_items=25`, `has_description_field=false` |
| 8c | MCP `view_cart` (`{}`) | `isError=false` | `2921.7` | `is_empty=true`, `cart_id=null`, `version=0`, `total="0.00"`, `effective_budget="300.00"`, `eta_minutes=null` |

---

## 2. Discovered Tool Metadata (`tools/list`)

Exact ordered list:
1. `search_restaurants` (`readOnlyHint=true`)
2. `get_menu` (`readOnlyHint=true`)
3. `add_to_cart` (`readOnlyHint=false`)
4. `view_cart` (`readOnlyHint=true`)
5. `preview_order` (`readOnlyHint=false`)
6. `place_order` (`readOnlyHint=false`)
7. `track_order` (`readOnlyHint=false`)
8. `cancel_order` (`readOnlyHint=false`)

All 8 expose strict closed `inputSchema` (`additionalProperties: false`, no `user_id`, `now`, or `commit`) and typed `outputSchema` (`type: "object"`).

---

## 3. Organizer Representative Query Result (Verified on Production)

Profile: `{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}` (city-center fallback coordinates).
Query: `{"min_spice_level":4,"max_eta_minutes":30,"open_only":true}`.

| Restaurant | Dish ID | Dish Name | Price (All-In) | Delivery Fee | Spice | Diet | Allergens | ETA |
|---|---|---|---:|---:|---:|---|---|---:|
| `R073` Tadka Cafe 73 | `D1815` | Kadai Paneer (Regular) | `₹272.00` | `₹0.00` | `4` | `veg` | `dairy` | `28 min` |
| `R085` Sweet Corner 85 | `D2114` | Mysore Masala Dosa (Regular) | `₹272.00` | `₹0.00` | `4` | `veg` | *(none)* | `19 min` |
| `R097` Dosa Junction 97 | `D2421` | Chole Bhature (Special) | `₹286.00` | `₹0.00` | `4` | `veg` | `gluten` | `24 min` |
| `R025` Dosa Co 25 | `D0618` | Kadai Paneer (Regular) | `₹272.00` | `₹0.00` | `4` | `veg` | `dairy` | `28 min` |

Matches local baseline (`4` qualifying dishes) and REST `GET /api/restaurants` (`matches_rest_search=true`).

### Additional Independent External Verification Observations (Reconciled in Phase 5A)
The following supplementary observations were supplied from an independent external verification run against the same deployment (not re-executed by this agent):
- Unauthenticated `GET /mcp` returned HTTP `401` JSON.
- The same 4 qualifying Bengaluru dishes (`D1815`, `D2114`, `D2421`, `D0618`) qualified under strict `₹299.99`.
- **Important agent constraint finding:** Omitting `open_only=true` returned an additional closed restaurant (**`R091`**) containing three otherwise qualifying dishes. Genie must explicitly pass `open_only=true` when searching for immediately orderable food.
- **Constraint check finding:** A profile-compatible menu item can still violate a temporary delivery deadline or spice constraint; always retain and verify every active constraint.

---

## 4. Operational Observations & Remaining Gaps

- **Cold-start latency:** First DB-hitting request (`/ready`) took **`7.7s`** (Vercel Python cold wake + Neon wake); subsequent authenticated MCP calls completed in **`1.5s–3.9s`** (expected cross-region TLS + serverless auth DB lookup). Use ≥`30s` client timeouts in the Phase 6 live eval harness.
- **Zero deployment blockers detected:** Exact `/mcp` works statelessly with zero trailing-slash redirects, zero Host `421` errors, and zero Vercel Deployment Protection walls.
- **What was NOT tested here (still pending for Phase 6):**
  - Third-party GUI/IDE client transcript (MCP Inspector / Claude Desktop / Cursor) on the public URL.
  - Mutating write flow (`add_to_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`) on production (intentionally avoided during read-only smoke test).
  - Genie agent (`LLMProvider`), React UI, incognito browser walkthrough, and 25–40 intent live evaluations.
  - One synthetic eval user record created by `POST /api/eval/token` remains isolated on production (zero orders/carts created).
