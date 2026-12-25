# Twiggy Genie — Live Gemini API & In-Process MCP Verification (Phase 5A.5)

**Date:** 2026-12-24 · **Branch:** `feature/genie-agent`
**Verification Tier:** **Real Gemini API** (Google AI Studio `twiggy-genie`, **free tier**, paid billing NOT activated) + **Local in-process `/mcp`** (isolated temp SQLite inside actual FastAPI lifespan).
**Harness:** [`scripts/verify_gemini_live.py`](../scripts/verify_gemini_live.py) (explicit `--confirm-live` opt-in, hard cap `10` requests, SDK retries disabled via `HttpRetryOptions(attempts=1)`, never collected by ordinary `pytest`).

---

## 1. Configuration & Model Metadata

| Setting | Verified Value |
|---|---|
| `GEMINI_API_KEY` | **`PRESENT`** *(never printed or logged)* |
| `LLM_PROVIDER` | `gemini` *(no silent mock fallback)* |
| `LLM_MODEL` | `gemini-3.5-flash-lite` (`models/gemini-3.5-flash-lite`, "Gemini 3.5 Flash Lite") |
| `google-genai` SDK | `2.34.0` (`>=2.34.0,<3.0`) |
| `HttpRetryOptions.attempts` | **`1`** *(uncontrolled SDK retries disabled)* |
| Model metadata check (`models.get`) | Accessible (`input_token_limit=1,048,576`, `output_token_limit=65,536`) |
| Database target | Isolated temp SQLite (`DATABASE_URL` overridden in harness; **zero** Neon/prod DB calls) |
| Production commerce mutations | **None** |

---

## 2. Live Generation Requests Summary (**3 of 10 Cap Consumed**)

| Step | Purpose | HTTP / Result | Latency (ms) | Input Tokens | Output Tokens | Total Tokens | Cost |
|---|---|---|---:|---:|---:|---:|---|
| Req 1 | Direct async streaming (`"Reply with exactly: GEMINI_STREAM_OK"`, no tools) | OK — 2 chunks, `stop_reason="stop"`, `"GEMINI_STREAM_OK"` | `3,800` | `15` | `6` | `21` | `unknown` (`cost_known=false`) |
| Req 2 | Natural-language tool calling w/ all 7 permitted MCP schemas (`place_order` withheld) | OK — `schemas_accepted_by_api=true`, `stop_reason="tool_calls"`, `has_thought_signature=true` | `2,774` | `3,426` | `66` | `3,492` | `unknown` (`cost_known=false`) |
| Req 3 | Tool-response round-trip (`FunctionResponse` + preserved `call_id` + `thought_signature`) | OK — `tool_results_accepted_by_api=true`, `stop_reason="stop"`, `followup_tool_calls=[]` | `2,092` | `4,544` | `257` | `4,801` | `unknown` (`cost_known=false`) |
| **Total** | **3 live generation calls** | **3/3 succeeded** | **`8,666`** *(model only)* | **`7,985`** | **`329`** | **`8,314`** | **`unknown`** |

*(Exact live billing/pricing was not asserted; `TokenUsage.cost_known=False` and `cost_usd=None`.)*

---

## 3. Live Schema Acceptance & Tool Discovery

- `McpToolClient` discovered **all 8** mandatory MCP tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`).
- **7 permitted tools** (`LLM_EXPOSED_MCP_TOOLS`) were converted via `mcp_tool_to_gemini_schema()` (JSON Schema 2020-12 / OpenAPI 3.1 `type: [T, "null"]`, `enum` containing `null`, `Decimal` unions normalized to exact string pattern) and sent to the **live Gemini API**.
- **Verified live:** Google's endpoint accepted all 7 converted `parameters_json_schema` definitions without error (`HTTP 200 OK`). `place_order` remained withheld from Gemini.

---

## 4. Sanitized Real Round-Trip Transcript

- **Eval identity:** Fresh isolated eval token (`diet="veg"`, `allergens=["peanut"]`, `city="Bengaluru"`, `budget=300`, city-center fallback coords). Token never sent to Gemini or logged.
- **User prompt:**
  > "I'm hungry. Find me something spicy and vegetarian under ₹300 in Bengaluru. I have a peanut allergy and need delivery within 30 minutes."
- **Gemini generated tool call (`call_3202314812701386719`, `has_thought_signature=true`):**
  ```json
  {
    "city": "Bengaluru",
    "diet": "veg",
    "exclude_allergens": ["peanut"],
    "budget": "299.99",
    "min_spice_level": 3,
    "max_eta_minutes": 30,
    "open_only": true
  }
  ```
- **Local MCP execution (`search_restaurants`, `38 ms`, `ok=true`, `effective_budget="299.99"`, `used_city_fallback=true`, `total=5`):**
  | Restaurant | Rating | Dish ID | Dish Name | Price | Spice | Allergens | ETA |
  |---|---:|---|---|---:|---:|---|---:|
  | `R073` Tadka Cafe 73 | `4.6` | `D1815` | Kadai Paneer (Regular) | `₹272.00` | `4` | `dairy` | `28 min` |
  | `R085` Sweet Corner 85 | `4.6` | `D2114` | Mysore Masala Dosa (Regular) | `₹272.00` | `4` | *(none)* | `19 min` |
  | `R109` Urban Junction 109 | `4.4` | `D2707` | Pani Puri (Regular) | `₹92.00` | `3` | `gluten` | `25 min` |
  | `R097` Dosa Junction 97 | `3.8` | `D2421` | Chole Bhature (Special) | `₹286.00` | `4` | `gluten` | `24 min` |
  | `R025` Dosa Co 25 | `3.6` | `D0618` | Kadai Paneer (Regular) | `₹272.00` | `4` | `dairy` | `28 min` |
  - All 4 previously verified `spice>=4` dishes (`D1815`, `D2114`, `D2421`, `D0618`) are present; `D2707` (`spice=3`) was included solely because Gemini chose `min_spice_level=3` for the ambiguous word "spicy".
  - Zero closed restaurants (e.g., `R091` excluded), zero non-veg/peanut dishes, zero prices over `₹299.99`, zero ETAs over `30 min`.
- **Credential check:** `no_credentials_to_gemini=true`. Post-check `view_cart`: `is_empty=true` (zero unauthorized mutations).
- **Gemini final natural-language response (verbatim):**
  > I found a few great spicy vegetarian options under ₹300 with delivery in under 30 minutes and no peanuts:
  > 1. **Tadka Cafe 73** (North Indian • 4.6 ⭐) — **Kadai Paneer (Regular)** — ₹272.00 (Spice: 4/5, ETA: 28 mins)
  > 2. **Sweet Corner 85** (South Indian • 4.6 ⭐) — **Mysore Masala Dosa (Regular)** — ₹272.00 (Spice: 4/5, ETA: 19 mins)
  > 3. **Dosa Junction 97** (North Indian • 4.1 ⭐) — **Chole Bhature (Special)** — ₹286.00 (Spice: 4/5, ETA: 24 mins)
  > 4. **Urban Junction 109** (Street Food • 4.4 ⭐) — **Pani Puri (Regular)** — ₹92.00 (Spice: 3/5, ETA: 25 mins)
  > Would you like to add one of these to your cart?

---

## 5. Honest Findings & Corrections Recorded

1. **Ambiguous "spicy" threshold:** Gemini independently picked `min_spice_level=3` instead of `4`. Valid interpretation of natural language, not a guardrail violation (never hardcode Intent 1's `4`).
2. **Minor rating-level attribution slip:** Item 3 printed `Dosa Junction 97 (North Indian • 4.1 ⭐)`, mixing dish rating (`D2421`: `4.1`) into the restaurant rating slot (`R097`: `3.8`). Phase 5B/UI should display structured cards from MCP output alongside text so users always see exact restaurant vs dish ratings.
3. **Selective display:** Gemini listed 4 of the 5 matches (omitting `D0618` Kadai Paneer at `R025`, rating `3.6`, duplicate name of `R073`'s `4.6`). Zero fabricated dishes, prices, ETAs, or closed shops.
4. **Harness key-name fix (no extra API call):** Initial `scripts/verify_gemini_live.py` inspected `rest["dishes"]` / `dish["dish_id"]` instead of MCP's actual `rest["matching_dishes"]` / `dish["id"]`, logging `matched_dish_ids: []` even though `sanitized_data` held all 5 dishes. Fixed in `scripts/verify_gemini_live.py` (`contains_expected_4` vs `exact_expected_4`); did not re-spend live quota.

---

## 6. In-Process `ASGITransport` vs Loopback HTTP Comparison

Verified in [`tests/test_agent_mcp_asgi.py`](../tests/test_agent_mcp_asgi.py) inside the actual stock FastAPI lifespan (`async with app.router.lifespan_context(app):`):
- Verified: MCP initialization, 8-tool discovery, `search_restaurants` (`4`), `get_menu(R073)` (`25`), `view_cart` (empty), `add_to_cart(D1815)` → `272.00`, Bob isolation, invalid bearer `401` → `McpAuthError`, cross-task `aclose()` guard (`MCP_CROSS_TASK_CLOSE`), idempotent close, trace redaction, and AST check confirming zero direct `sqlalchemy`/`app.db`/`app.models`/`app.services`/`app.api` imports in `backend/app/agent/`.
- **Observed sequence latency** (`initialize` + `list_tools` + `search_restaurants` + `get_menu` + `view_cart`):
  - In-process `ASGITransport`: **`132.2 ms`**
  - Loopback HTTP (`127.0.0.1`): **`313.9 ms`** (**~2.37× faster** in-process, avoiding TCP socket overhead)
- **Constraint:** `httpx.ASGITransport` does not emit ASGI lifespan events itself; always construct it inside an already-running FastAPI lifespan (such as live `POST /api/chat/stream` handlers).

---

## 7. Timeout Budget vs Vercel Duration & Quota Strategy (Phase 5B Design)

- **Gap identified:** Current per-call caps (`LLM_TIMEOUT_SECONDS=30`, `MCP_TIMEOUT_SECONDS=20`, `AGENT_MAX_TOOL_ITERATIONS=8`) allow a theoretical worst case of **`8 × (30 + 20) = 400 s`**, which **exceeds Vercel Fluid Compute Hobby's `300 s` `maxDuration`** (see [DEPLOYMENT.md](DEPLOYMENT.md) §2; no `vercel.json` overrides exist yet).
- **Phase 5B overall per-turn deadline design:**
  - Add `AGENT_TURN_DEADLINE_SECONDS=120` (well below `300 s`, leaving headroom for `~7.7 s` cold wakes and SSE keep-alives).
  - Reserve `AGENT_CLEANUP_RESERVE_SECONDS=15` for DB turn persistence, emitting terminal `error`/`done` SSE frames, and same-task `McpToolClient` cleanup.
  - Bound every SDK/MCP await to `min(configured_timeout, max(1.0, remaining_budget - cleanup_reserve))`; stop starting new iterations when `remaining_budget < cleanup_reserve + min_call_budget` (e.g., `< 15 + 5 = 20 s`) so new calls never eat into the cleanup reserve.
- **Quota, `429` / `503` & retry policy (account-specific limits not invented):**
  - Keep SDK retries disabled (`HttpRetryOptions(attempts=1)`).
  - **Safe read-only calls (`search_restaurants`, `get_menu`, `view_cart`, or pre-write `LLM` step):** optional single bounded retry with jittered backoff on transient `503` inside remaining turn budget.
  - **`429` quota exhaustion:** fail fast (do not burn remaining daily quota retrying); emit retryable-later `PROVIDER_RATE_LIMITED` with graceful user message.
  - **Ambiguous/non-idempotent mutations (`add_to_cart`, `place_order`, `cancel_order`):** **zero automatic retries**; reconcile authoritative state (`GET /api/cart`, `GET /api/orders`) before surfacing retry.
  - **Conservation:** enforce per-user chat rate limiting (backed by DB/Upstash once multi-instance scaling matters; note current limiter is per-instance in-memory), keep `AGENT_MAX_OUTPUT_TOKENS=1024`, truncate oversized tool payloads (`16,000` chars), and keep live Gemini tests strictly opt-in (`--confirm-live`).

---

## 8. Remaining Limitations (Not Tested Here)

- Multi-turn edits (`"make it two"`, paneer swap), clarifications, prompt-injection defense against the live model, preview/dual approval (`₹2,000` vs `₹2,001`), order tracking/cancellation through Gemini, and `POST /api/chat/stream` SSE remain for Phases 5B–6.
- Production mutating order E2E and external GUI MCP client transcript (MCP Inspector / Claude Desktop / Cursor) remain for Phase 6.
- Exact `gemini-3.5-flash-lite` pricing must be checked in Google AI Studio / official pricing before quoting USD/INR cost in Phase 6.
