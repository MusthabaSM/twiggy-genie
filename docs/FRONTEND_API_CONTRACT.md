# Twiggy Genie — Frontend API Contract (Phase 5C → Phase 5D)

**Date:** 2026-12-25 · **Branch:** `feature/genie-agent` · **Status:** Phase 5C.5 backend integration finalized & locally verified (durable `client_request_id` idempotency via `0004_chat_request_idempotency` on disposable SQLite & PG 18, pre-tool & post-tool factual stream guards, exclusive XOR consent, `70/70` independent regressions; React UI Phase 5D not started; shared Neon stays at `0002_checkout_context`; Vercel `0003`+`0004` & `AGENT_APPROVAL_KEY` pending).
**Source of Truth:** [`backend/app/api/chat.py`](../backend/app/api/chat.py), [`backend/app/schemas/chat.py`](../backend/app/schemas/chat.py), [`backend/app/agent/events.py`](../backend/app/agent/events.py), [`backend/app/agent/state.py`](../backend/app/agent/state.py), [`backend/app/api/commerce.py`](../backend/app/api/commerce.py), [`backend/app/api/orders.py`](../backend/app/api/orders.py).

---

## 1. Authentication & Security Requirements

- **Every chat, cart, profile, restaurant, and order endpoint** requires:
  ```http
  Authorization: Bearer <opaque-bearer-token>
  ```
- Tokens originate from `POST /api/auth/signup`, `POST /api/auth/login`, or `POST /api/eval/token` (fresh isolated user per call).
- **Never** send `user_id`, `total`, `price`, `cart`, `confirmation_id`, `extra_approval_token`, or `approved_override` in request JSON — `ChatStreamRequest` uses `extra="forbid"` and rejects unknown fields with HTTP `422 VALIDATION_ERROR`.
- **Auth runs before configuration/session lookups:** missing, malformed, invalid, expired, or revoked tokens return HTTP `401` (`code: "UNAUTHENTICATED"`, `WWW-Authenticate: Bearer`).
- **Browser `fetch()` only (NOT `EventSource`):** native `EventSource` cannot send `POST` bodies or `Authorization` headers.
- **CORS:** `expose_headers: ["X-Request-ID"]` is enabled; configure `CORS_ALLOWED_ORIGINS` to include the Vite origin (`http://localhost:5173`) and production frontend domain.

---

## 2. Exact Endpoints

| Method | Path | Query / Body | Response | Purpose |
|---|---|---|---|---|
| `POST` | `/api/auth/signup` | `SignupRequest` (`email`, `password` min 8, `city`, `diet`, optional `full_name`/`address`/`lat`+`lng`/`allergens`/`default_budget`) | `201 AuthResponse` (`token`, `token_type: "bearer"`, `expires_at`, `profile: ProfileResponse`) | Create account + profile (Argon2id password hash, SHA-256 token hash) |
| `POST` | `/api/auth/login` | `LoginRequest` (`email`, `password`) | `200 AuthResponse` | Authenticate and issue opaque bearer token |
| `POST` | `/api/auth/logout` | *(none)* | `200 LogoutResponse` | Revoke active bearer token immediately |
| `POST` | `/api/eval/token` | `EvalTokenRequest` (`diet`, `city`, optional `allergens`/`budget`/`full_name`/`address`/`lat`+`lng`) | `200 { "token": string }` | Create fresh isolated evaluation user (exact organizer contract) |
| `GET` | `/api/profile` | *(none)* | `200 ProfileResponse` | Authenticated profile with effective coordinates & `uses_fallback_coordinates` |
| `PATCH` | `/api/profile` | `ProfileUpdateRequest` (partial fields; `lat` and `lng` must be paired) | `200 ProfileResponse` | Update profile (row-locked with checkout) |
| `GET` | `/api/restaurants` | Query: `query`, `city`, `cuisine`, `diet`, `veg_only`, `exclude_allergens`, `min_price`, `max_price`, `budget`, `min_rating`, `min_dish_rating`, `min_spice_level`, `max_spice_level`, `max_eta_minutes`, `open_only`, `quantity`, `limit`, `offset` | `200 SearchResult` | Authenticated restaurant/dish discovery (same service as MCP `search_restaurants`) |
| `GET` | `/api/restaurants/{restaurant_id}/menu` | Query: `query`, `diet`, `veg_only`, `exclude_allergens`, `max_price`, `budget`, `compatible_only`, `limit` (`1–25`), `offset` | `200 MenuResult` | Browse menu with live diet/allergen compatibility & `blocked_reasons` |
| `GET` | `/api/cart` | Optional read-only overlays: `budget`, `diet`, `exclude_allergens`, `max_eta_minutes`, `preferences` | `200 CartSnapshot` | Authoritative live cart snapshot & persisted `order_constraints` |
| `POST` | `/api/cart/items` | `CartMutationInput` (`mode`, `dish_id?`, `replace_dish_id?`, `quantity?`, `budget?`, `diet?`, `exclude_allergens?`, `max_eta_minutes?`, `preferences?`, `reset_order_constraints?`) | `200 CartMutationResult` | Add/set/replace/remove/clear cart or update temporary order constraints (`Cart.version++`) |
| `PATCH` | `/api/cart/items/{dish_id}` | `PatchCartItemRequest` (`quantity >= 0`, optional constraints) | `200 CartMutationResult` | Set exact line quantity (`0` removes the item) |
| `DELETE` | `/api/cart/items/{dish_id}` | *(none)* | `200 CartMutationResult` | Remove dish line from cart |
| `POST` | `/api/orders/preview` | Optional `PreviewOrderInput` (`delivery_address?`, `special_instructions?`, `max_eta_minutes?`, `preferences?`, constraints) | `200 PreviewOrderResult` | Direct REST preview (note: Genie chat UI uses `POST /api/chat/stream` so secrets stay server-side) |
| `POST` | `/api/orders/place` | `PlaceOrderInput` (`confirmation_id`, `extra_approval_confirmed?`, `extra_approval_token?`, `delivery_address?`) | `201 PlaceOrderResult` | Atomic single-use redemption (external/direct REST; Genie uses `approval_action`) |
| `GET` | `/api/orders` | *(none)* | `200 OrderListResponse` | List authenticated user's orders |
| `GET` | `/api/orders/{order_id}` | *(none)* | `200 TrackOrderResult` | Live timestamp-simulated tracking timeline |
| `POST` | `/api/orders/{order_id}/cancel` | Optional `{ "reason"?: string }` | `200 CancelOrderResult` | Cancel eligible (`PLACED`/`ACCEPTED`) order |
| `POST` | `/api/chat/stream` | `ChatStreamRequest` JSON | `200 text/event-stream; charset=utf-8` (or pre-stream JSON error) | Run one turn via `GenieOrchestrator.run_turn()` & stream 14 canonical SSE events (`X-Idempotent-Replay: true` on replay) |
| `GET` | `/api/chat/sessions` | `limit` (`1–100`, default `20`), `offset` (`0–10000`, default `0`) | `200 ChatSessionListResponse` | List authenticated user's conversations (`updated_at DESC, id DESC`) |
| `GET` | `/api/chat/sessions/{conversation_id}` | `messages_limit` (`1–200`, default `50`), `messages_offset` (`0–100000`, default `0`) | `200 ChatSessionDetailResponse` | Restore UI-safe state, `pending_preview`, `constraints`, `messages` (**zero `tool_audit`, zero ciphertexts**) |
| `GET` | `/api/chat/sessions/{conversation_id}/messages` | `limit` (`1–200`, default `50`), `offset` (`0–100000`, default `0`) | `200 ChatMessagePageResponse` | Paginated chronological messages (`seq ASC`) |

---

## 3. Request & Response Schemas

### `POST /api/chat/stream` Body (`ChatStreamRequest`)
```json
{
  "conversation_id": "optional-uuid-omit-to-start-new",
  "message": "optional non-empty string (<= 2000 chars)",
  "approval_action": {
    "type": "confirm_order | confirm_high_value | reject_preview",
    "preview_ref": "uuid-from-order_preview-event"
  },
  "client_request_id": "optional-safe-id (<= 64 chars, ^[A-Za-z0-9_.:-]+$)"
}
```
- **Required rule (exclusive XOR, Phase 5B.6):** Provide **exactly one** of non-empty `message` or `approval_action` (sending neither or both returns HTTP `422 VALIDATION_ERROR`; `ApprovalGate` independently rejects mixed text + button input with `CONTRADICTORY_CONSENT`).
- **New conversation:** omit `conversation_id`. Read `conversation_id` from the first `message_start` SSE event and store it for subsequent turns.
- **Continue conversation:** send the returned `conversation_id`.
- **Durable `client_request_id` idempotency (Phase 5C.5, migration `0004_chat_request_idempotency`):**
  - Generate a fresh UUID-like `client_request_id` (`<= 64` chars, `^[A-Za-z0-9_.:-]+$`) for **every distinct user action**, and reuse the **same** ID only when retrying that exact request payload.
  - Scoped strictly per `(user_id, client_request_id)` across initial conversation creation (`conversation_id: null`), continuing sessions, restarts, and serverless instances (`24h` retention, opportunistically pruned per user).
  - **Completed replay:** returns `200 text/event-stream` with `X-Idempotent-Replay: true` and scrubbed stored events (zero LLM calls, zero MCP calls, zero duplicate mutations, zero secrets).
  - **In-progress duplicate:** returns pre-stream HTTP **`409 REQUEST_IN_PROGRESS`**.
  - **Conflicting payload reuse** (different `message`, `conversation_id`, or `approval_action`): returns pre-stream HTTP **`409 REQUEST_ID_CONFLICT`**.
  - **Uncertain prior write** (crash/disconnect/timeout after write-ahead `wrote_mutation=true`): returns pre-stream HTTP **`409 REQUEST_OUTCOME_UNCERTAIN`** with read-only reconciled `details.cart` (and `details.conversation_id` when known) — **never auto-replayed**. Always inspect `details.cart` / `GET /api/orders` before issuing a new `client_request_id`.
  - **Pre-write safe failure (`failed_safe`):** e.g., `429`/`503`/`404` before any non-idempotent MCP tool ran — safely retryable with the **same** `client_request_id`.
  - **Concurrent different-ID turns** on the same `conversation_id`: rejected pre-stream with HTTP **`409 TURN_CONFLICT`**.
  - **Honest limitation:** Because `/mcp` writes and idempotency completion occupy separate transactions, a hard process crash *between* `/mcp` committing `add_to_cart`/`place_order` and finalizing `completed` leaves `wrote_mutation=true` (`REQUEST_OUTCOME_UNCERTAIN`). This prevents double-mutation rather than claiming cross-transaction exactly-once semantics.

### `GET /api/chat/sessions` (`ChatSessionListResponse`)
```json
{
  "sessions": [
    {
      "conversation_id": "6aa3b841-2d85-410a-89a9-db794946d650",
      "title": "I'm hungry. Find me something spicy...",
      "state": "AWAITING_CONFIRMATION",
      "active_order_id": null,
      "last_cart_version": 1,
      "created_at": "2026-12-25T08:00:00+00:00",
      "updated_at": "2026-12-25T08:01:02+00:00",
      "expires_at": "2026-12-26T08:01:02+00:00"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0,
  "has_more": false
}
```

### `GET /api/chat/sessions/{conversation_id}` (`ChatSessionDetailResponse`)
Contains: `conversation_id`, `title`, `state`, `version`, `active_order_id`, `last_cart_version`, `constraints`, `display_context`, `pending_clarification`, `pending_preview` (`preview_ref`, `cart_version`, `total`, `restaurant_id`, `delivery_address`, `requires_extra_approval`, `stage`, `expires_at` — **never** encrypted secrets), `created_at`, `updated_at`, `expires_at`, `messages`, `messages_total`, `messages_has_more`.

### `GET /api/chat/sessions/{conversation_id}/messages` (`ChatMessagePageResponse`)
```json
{
  "conversation_id": "6aa3b841-2d85-410a-89a9-db794946d650",
  "messages": [
    {
      "seq": 0,
      "role": "user",
      "content": "Find spicy veg food under ₹300",
      "structured_payload": null,
      "created_at": "2026-12-25T08:00:00+00:00"
    }
  ],
  "total": 2,
  "limit": 50,
  "offset": 0,
  "has_more": false
}
```
- **Sanitization guarantee:** `tool_audit`, `confirmation_id`, `confirmation_id_enc`, `extra_approval_token`, `extra_approval_token_enc`, `thought_signature`, `provider_metadata`, `reasoning`, `thinking`, and bearer tokens are stripped from all public endpoints.

---

## 4. SSE Framing, Headers & All 14 Canonical Events

- **Response headers:**
  - `Content-Type: text/event-stream; charset=utf-8`
  - `Cache-Control: no-cache, no-store, no-transform`
  - `Connection: keep-alive`
  - `X-Accel-Buffering: no`
  - `X-Request-ID: <correlation-id>`
- **Encoding:** Genuine UTF-8 (`ensure_ascii=False`) preserving `₹`, accented characters (`Café`), and Tamil (`வணக்கம்`). Literal newlines inside JSON values are JSON-escaped (`\\n`) so every `data:` payload stays a single SSE line.
- **Keep-alive:** Idle waits emit `: keep-alive\n\n` approximately every `15s` — ignore comment lines beginning with `:`.
- **Common envelope on every event JSON:**
  `{ "conversation_id": string, "turn_id": string, "seq": number, "timestamp": string, "type": string, ... }`

| `event:` / `type` | Additional Fields | Example Sanitized Payload |
|---|---|---|
| `message_start` | `state`, `is_new_conversation` | `{"conversation_id":"...","turn_id":"...","seq":0,"timestamp":"...","type":"message_start","state":"IDLE","is_new_conversation":true}` |
| `text_delta` | `text` | `{"...","type":"text_delta","text":"Found ₹272 Mysore Masala Dosa."}` |
| `tool_call_start` | `tool_call_id`, `tool_name`, `sanitized_args` | `{"...","type":"tool_call_start","tool_call_id":"call_1","tool_name":"search_restaurants","sanitized_args":{"city":"Bengaluru","open_only":true}}` |
| `tool_call_result` | `tool_call_id`, `tool_name`, `latency_ms`, `sanitized_summary`, `truncated`, `structured_data?` | `{"...","type":"tool_call_result","tool_call_id":"call_1","tool_name":"search_restaurants","latency_ms":38,"sanitized_summary":{"total":4},"truncated":false,"structured_data":{"kind":"search_results","restaurants":[...]}}` *(Phase 5D.2 optional allowlisted, redacted, bounded projection strictly for `search_restaurants` and `get_menu`; `null` otherwise; zero descriptions or secrets)* |
| `tool_call_error` | `tool_call_id`, `tool_name`, `latency_ms`, `error_code`, `message`, `retryable` | `{"...","type":"tool_call_error","tool_call_id":"c2","tool_name":"add_to_cart","latency_ms":12,"error_code":"BUDGET_EXCEEDED","message":"Cart exceeds budget","retryable":false}` |
| `cart_updated` | `cart` (`CartSnapshot`) | `{"...","type":"cart_updated","cart":{"version":1,"is_empty":false,"restaurant_id":"R085","total":"272.00","eta_minutes":19,"items":[...]}}` |
| `clarification_required` | `clarification` (`question`, `reason`, `candidate_ids`) | `{"...","type":"clarification_required","clarification":{"question":"Which dish would you like to set to 2?","reason":"missing_selection","candidate_ids":[]}}` |
| `order_preview` | `preview`, `restaurant_id`, `restaurant_name`, `items`, `subtotal`, `delivery_fee`, `platform_fee`, `tax`, `total`, `delivery_address`, `estimated_eta_minutes`, `approval_instructions` | `{"...","type":"order_preview","preview":{"preview_ref":"...","cart_version":1,"requires_extra_approval":false,"stage":"initial"},"total":"272.00","delivery_fee":"0.00","tax":"0.00"}` |
| `approval_required` | `preview_ref`, `total`, `expires_at`, `prompt` | `{"...","type":"approval_required","preview_ref":"...","total":"272.00","expires_at":"...","prompt":"Please confirm explicitly to proceed."}` |
| `extra_approval_required` | `preview_ref`, `total`, `threshold` (`"2000.00"`), `expires_at`, `prompt` | `{"...","type":"extra_approval_required","preview_ref":"...","total":"2176.00","threshold":"2000.00","expires_at":"...","prompt":"Second explicit confirmation required."}` |
| `order_placed` | `order_id`, `status` (`"PLACED"`), `restaurant_name`, `total`, `estimated_eta_minutes`, `delivery_address`, `extra_approval_confirmed`, `placed_at` | `{"...","type":"order_placed","order_id":"...","status":"PLACED","restaurant_name":"Sweet Corner 85","total":"272.00","estimated_eta_minutes":19,"extra_approval_confirmed":false}` |
| `usage` | `usage` (`provider`, `model_id`, `input_tokens`, `output_tokens`, `total_tokens`, `cost_usd`, `cost_known`), `model_latency_ms`, `tool_latency_ms`, `tool_calls_succeeded`, `tool_calls_failed` | `{"...","type":"usage","usage":{"provider":"gemini","model_id":"gemini-3.5-flash-lite","input_tokens":3400,"output_tokens":90,"total_tokens":3490,"cost_usd":null,"cost_known":false},"model_latency_ms":2100,"tool_latency_ms":38,"tool_calls_succeeded":1,"tool_calls_failed":0}` |
| `error` | `code`, `message`, `retryable` | `{"...","type":"error","code":"PROVIDER_RATE_LIMITED","message":"LLM request paused...","retryable":true}` |
| `done` | `state`, `total_latency_ms`, `tool_calls_count` | `{"...","type":"done","state":"AWAITING_SELECTION","total_latency_ms":2450,"tool_calls_count":1}` |

---

## 5. Approval Button, Cart Sync, Cancellation & Error Behavior

- **Standard orders (`total <= ₹2,000.00`):** On `approval_required`, show **Confirm Order** (`{ type: "confirm_order", preview_ref }`) and **Reject** (`{ type: "reject_preview", preview_ref }`).
- **High-value orders (`total > ₹2,000.00`):** First click sends `confirm_order` → server emits **`extra_approval_required`**. Show a **distinct second confirmation button** sending `{ type: "confirm_high_value", preview_ref }`. Never auto-send both clicks!
- **Cart synchronization:** Replace UI cart state whenever `cart_updated` arrives (also call `GET /api/cart` on initial load and after any unexpected disconnect/error).
- **Pre-stream HTTP errors (JSON `{ error: { code, message, request_id, details? } }`):**
  - `401 UNAUTHENTICATED`: redirect to login / request fresh token.
  - `404 SESSION_NOT_FOUND`: session missing or owned by another user.
  - `409 TURN_CONFLICT`: previous turn still running or snapshot version drifted; keep composer disabled briefly and offer refresh.
  - `409 REQUEST_IN_PROGRESS`: another request with the exact same `client_request_id` is still running.
  - `409 REQUEST_ID_CONFLICT`: same `client_request_id` reused with a different `message`, `conversation_id`, or `approval_action` — generate a new ID for new actions.
  - `409 REQUEST_OUTCOME_UNCERTAIN`: prior attempt may have mutated state before failing/disconnecting; reconcile `error.details.cart` / `GET /api/cart` / `GET /api/orders` before sending a new `client_request_id`.
  - `410 SESSION_EXPIRED`: disable old thread and offer **New Chat**.
  - `422 VALIDATION_ERROR`: invalid body/UUID/pagination query.
  - `503 APPROVAL_VAULT_UNCONFIGURED` / `PROVIDER_UNCONFIGURED`: show maintenance message.
- **Post-header SSE errors (`error` → `done`):**
  - `PROVIDER_RATE_LIMITED` (`retryable: true`): back off; user may retry safely if no write ran.
  - `APPROVAL_EXPIRED` / `APPROVAL_MISMATCH` / `CART_MODIFIED`: prompt user to request a fresh preview (expired previews are automatically hidden and cleared on session reload when no active lease holds the row).
  - `CONTRADICTORY_CONSENT` / `CANCELLATION_NOT_AUTHORIZED` / `PREVIEW_ONLY_TURN_GUARD` / `READ_ONLY_TURN_GUARD` / `REFERENCE_MISMATCH`: deterministic Phase 5B.6 turn guards that reject mixed consent, unrequested cancellations, unauthorized writes during preview/read-only turns, or dish-reference substitution without mutating state.
  - **`retryable: false` with `"may have committed"`** or dropped TCP connection: **NEVER auto-replay** the turn! Immediately reconcile `GET /api/cart`, `GET /api/orders`, and `GET /api/chat/sessions/{conversation_id}`.
- **Cancellation:** Pass an `AbortController.signal` to `fetch()`; server cancels the single producer task, cleans up `McpToolClient` inside its owning task, and releases the DB turn lease automatically.

---

## 6. TypeScript-Compatible Types (Phase 5D Copy-Ready)

```ts
export type DietType = "veg" | "jain" | "eggetarian" | "nonveg";
export type AllergenCode =
  | "dairy"
  | "gluten"
  | "soy"
  | "peanut"
  | "tree_nut"
  | "egg"
  | "shellfish";

export interface SignupRequest {
  email: string;
  password: string; // min 8, max 128
  city: "Bengaluru" | "Chennai" | "Delhi" | "Hyderabad" | "Mumbai" | "Pune";
  diet: DietType;
  full_name?: string | null;
  address?: string | null;
  lat?: string | number | null; // paired with lng
  lng?: string | number | null;
  allergens?: AllergenCode[];
  default_budget?: string | number | null;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface ProfileResponse {
  user_id: string;
  email: string | null;
  is_eval: boolean;
  full_name: string | null;
  address: string | null;
  city: string;
  lat: string | null;
  lng: string | null;
  effective_lat: number;
  effective_lng: number;
  uses_fallback_coordinates: boolean;
  diet: DietType;
  allergens: string[];
  default_budget: string | null;
}

export interface AuthResponse {
  token: string;
  token_type: "bearer";
  expires_at: string;
  profile: ProfileResponse;
}

export interface CartLine {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: string;
  line_total: string;
  prep_minutes: number;
  veg_type: string;
  jain_friendly: boolean;
  allergens: string[];
  spice_level: number;
  blocked_reasons: string[];
}

export interface CartSnapshot {
  cart_id: string | null;
  version: number;
  restaurant_id: string | null;
  restaurant_name: string | null;
  is_open: boolean | null;
  items: CartLine[];
  is_empty: boolean;
  subtotal: string;
  delivery_fee: string;
  platform_fee: string;
  tax: string;
  total: string;
  effective_budget: string | null;
  remaining_budget: string | null;
  eta_minutes: number | null;
  uses_city_fallback: boolean;
  compatible_with_profile: boolean;
  constraint_issues: string[];
  order_constraints: {
    budget: string | null;
    diet: DietType | null;
    exclude_allergens: AllergenCode[];
    max_eta_minutes: number | null;
    preferences: string | null;
  };
}

export type OrderStatus =
  | "PLACED"
  | "ACCEPTED"
  | "PREPARING"
  | "OUT_FOR_DELIVERY"
  | "DELIVERED"
  | "CANCELLED";

export interface TrackOrderResult {
  order_id: string;
  restaurant: { id: string; name: string; city: string; cuisine: string };
  status: OrderStatus;
  is_terminal: boolean;
  can_cancel: boolean;
  delivery_address: string;
  items: {
    dish_id: string;
    restaurant_id: string;
    dish_name: string;
    unit_price: string;
    quantity: number;
    line_total: string;
  }[];
  subtotal: string;
  delivery_fee: string;
  platform_fee: string;
  tax: string;
  total: string;
  extra_approval_confirmed: boolean;
  placed_at: string;
  cancelled_at: string | null;
  estimate: {
    estimated_eta_minutes: number | null;
    eta_remaining_minutes: number;
    estimated_delivery_at: string | null;
    uses_city_fallback: boolean;
    note: string | null;
  };
  timeline: { status: OrderStatus; occurred_at: string; reason: string | null }[];
}

export type ConversationState =
  | "IDLE"
  | "DISCOVERING"
  | "AWAITING_CLARIFICATION"
  | "AWAITING_SELECTION"
  | "CART_ACTIVE"
  | "AWAITING_CONFIRMATION"
  | "AWAITING_EXTRA_APPROVAL"
  | "ORDER_PLACED"
  | "TRACKING";

export type ApprovalActionType =
  | "confirm_order"
  | "confirm_high_value"
  | "reject_preview";

export interface ChatStreamRequest {
  conversation_id?: string | null;
  message?: string | null;
  approval_action?: { type: ApprovalActionType; preview_ref: string } | null;
  client_request_id?: string | null;
}

export interface ChatSessionSummary {
  conversation_id: string;
  title: string | null;
  state: ConversationState;
  active_order_id: string | null;
  last_cart_version: number | null;
  created_at: string;
  updated_at: string;
  expires_at: string | null;
}

export interface PendingPreviewSummary {
  preview_ref: string;
  cart_version: number;
  total: string;
  restaurant_id: string;
  delivery_address: string;
  requires_extra_approval: boolean;
  stage: "initial" | "high_value";
  expires_at: string;
}

export interface ChatMessageItem {
  seq: number;
  role: "user" | "assistant" | "system_notice";
  content: string;
  structured_payload: Record<string, unknown> | null;
  created_at: string;
}

export interface BaseAgentEvent {
  conversation_id: string;
  turn_id: string;
  seq: number;
  timestamp: string;
}

export type AgentEvent =
  | (BaseAgentEvent & { type: "message_start"; state: ConversationState; is_new_conversation: boolean })
  | (BaseAgentEvent & { type: "text_delta"; text: string })
  | (BaseAgentEvent & { type: "tool_call_start"; tool_call_id: string; tool_name: string; sanitized_args: Record<string, unknown> })
  | (BaseAgentEvent & { type: "tool_call_result"; tool_call_id: string; tool_name: string; latency_ms: number; sanitized_summary: Record<string, unknown>; truncated: boolean })
  | (BaseAgentEvent & { type: "tool_call_error"; tool_call_id: string; tool_name: string; latency_ms: number; error_code: string; message: string; retryable: boolean })
  | (BaseAgentEvent & { type: "cart_updated"; cart: Record<string, unknown> })
  | (BaseAgentEvent & { type: "clarification_required"; clarification: { question: string; reason: string; candidate_ids: string[] } })
  | (BaseAgentEvent & { type: "order_preview"; preview: PendingPreviewSummary & { restaurant_name: string; threshold: string }; restaurant_id: string; restaurant_name: string; items: Record<string, unknown>[]; subtotal: string; delivery_fee: string; platform_fee: string; tax: string; total: string; delivery_address: string; estimated_eta_minutes: number; approval_instructions: string })
  | (BaseAgentEvent & { type: "approval_required"; preview_ref: string; total: string; expires_at: string; prompt: string })
  | (BaseAgentEvent & { type: "extra_approval_required"; preview_ref: string; total: string; threshold: string; expires_at: string; prompt: string })
  | (BaseAgentEvent & { type: "order_placed"; order_id: string; status: "PLACED"; restaurant_name: string; total: string; estimated_eta_minutes: number; delivery_address: string; extra_approval_confirmed: boolean; placed_at: string })
  | (BaseAgentEvent & { type: "usage"; usage: { provider: string; model_id: string; input_tokens: number | null; output_tokens: number | null; total_tokens: number | null; cost_usd: string | null; cost_known: boolean }; model_latency_ms: number; tool_latency_ms: number; tool_calls_succeeded: number; tool_calls_failed: number })
  | (BaseAgentEvent & { type: "error"; code: string; message: string; retryable: boolean })
  | (BaseAgentEvent & { type: "done"; state: ConversationState; total_latency_ms: number; tool_calls_count: number });
```

---

## 7. Browser `fetch()` SSE Streaming Example

```ts
export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code: string,
    public readonly details: Record<string, unknown> | null = null,
    public readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function streamChatTurn(
  baseUrl: string,
  bearerToken: string,
  body: ChatStreamRequest,
  onEvent: (event: AgentEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${baseUrl}/api/chat/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${bearerToken}`,
    },
    body: JSON.stringify(body),
    signal,
  });

  if (!res.ok) {
    // Pre-stream error (401/404/409/410/422/503) returns canonical JSON envelope.
    // Preserve status, code, details (e.g. REQUEST_OUTCOME_UNCERTAIN details.cart) & requestId.
    const errBody = await res.json().catch(() => null);
    const err = errBody?.error;
    throw new ApiError(
      err?.message ?? `HTTP ${res.status}`,
      res.status,
      err?.code ?? "HTTP_ERROR",
      err?.details ?? null,
      err?.request_id ?? res.headers.get("X-Request-ID"),
    );
  }
  if (!res.body) throw new Error("Missing SSE response stream.");

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let sawDone = false;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      if (!block.trim() || block.startsWith(":")) continue; // Skip ': keep-alive'

      const dataLines = block
        .split("\n")
        .filter((l) => l.startsWith("data:"))
        .map((l) => l.slice(5).trimStart());
      if (dataLines.length > 0) {
        const event = JSON.parse(dataLines.join("\n")) as AgentEvent;
        if (event.type === "done") sawDone = true;
        onEvent(event);
      }
    }
  }

  if (!sawDone) {
    throw new Error(
      "Stream ended before terminal 'done' event. Reconcile /api/cart and /api/orders before retrying.",
    );
  }
}
```
- Render every restaurant name, dish name, description, and assistant string as **escaped plain text** (never `dangerouslySetInnerHTML`).


## Phase 5D.2.1 Additive Contract Notes (2026-12-25)

- `ToolCallErrorEvent` accepts optional `details: dict[str, Any] | None = None` (backward-compatible, redacted).
- `SearchStructuredData` and `MenuStructuredData` include optional `summary_text?: string`.
- `ChatMessageItem.structured_payload` (existing column, zero migration) may contain scrubbed, bounded `recommendations` (latest 4), `tool_activity` (max 10), `conversational_summary`, and `error_meta` for faithful reload restoration. Restored cards must be treated as historical and re-validated on every action; never restore expired/consumed approvals as actionable.
- `ChatStreamRequest.display_text?: string | null` (max 500 chars, valid only when `message` is provided; included in `client_request_id` idempotency fingerprint when non-null). Stores clean customer-facing label for structured UI button actions inside the user message's `structured_payload["display_text"]` without altering authoritative `message` IDs or user-authored prompts.

---

## Phase 5D.3 Checkout UI & Cart Mutation Notes

- `CartPanel` edits execute against `PATCH /api/cart/items/{dish_id}`, `DELETE /api/cart/items/{dish_id}`, and `POST /api/cart/items` (`{"mode": "clear"}`) — zero frontend commerce rules; every effective change bumps `Cart.version` and invalidates prior confirmations.
- `Review order` streams `"Preview my order"` through `POST /api/chat/stream` → MCP `preview_order` → `OrderPreviewEvent` (extended with optional UI-safe `city`, `uses_city_fallback`, `effective_budget`, `remaining_budget`, `effective_diet`, `excluded_allergens`, `order_constraints`, `special_instructions`).
- Approval buttons send `approval_action: { type: "confirm_order" | "confirm_high_value" | "reject_preview", preview_ref }` with **no** `message` and a fresh `client_request_id`.
- Uncertain placement recovery uses read-only `GET /api/chat/checkout-status` (passing `client_request_id`, `conversation_id`, and `preview_ref`) alongside `GET /api/cart` and `GET /api/chat/sessions/{conversation_id}` — never blind retries and never `GET /api/orders` restaurant+total heuristics.

---

## Phase 5D.3.1 Part A & Phase 5D.4 Order Workspace Notes

- `GET /api/chat/checkout-status?client_request_id=<id>&conversation_id=<uuid>&preview_ref=<uuid>` returns `CheckoutStatusResponse` (`status: "confirmed" | "high_value_required" | "not_placed" | "uncertain"`, `correlation_source`, `conversation_id`, `order`, `pending_preview`, `error_code`) correlated strictly via completed `order_placed` events or write-ahead SHA-256 `orders.confirmation_id` digest markers (zero raw confirmation IDs, approval tokens, or vault ciphertext exposed). `preview_ref` is enforced on both completed and digest recovery paths; obsolete Stage 1 `extra_approval_required` rows never resume cleared or unrelated previews.
- `GET /api/orders` returns `OrderListResponse` (`orders`, `total`, latest-first, lazy status catch-up).
- `GET /api/orders/{order_id}` returns `TrackOrderResult` with immutable checkout snapshots (`items`, `subtotal`, `delivery_fee`, `platform_fee`, `tax`, `total`, `delivery_address`, `preferences_snapshot`, `special_instructions`, `extra_approval_confirmed`, `estimate`, reached-only `timeline`, `can_cancel`, `is_terminal`).
- `POST /api/orders/{order_id}/cancel` accepts optional `{"reason": "..."}` (`<= 250` chars) and returns `CancelOrderResult` (`status: "CANCELLED"`, `cancelled_at`, `refund_note: "Simulated order cancelled; no payment was charged."`).
- `ChatMessageItem.structured_payload` may include UI-safe `placed_order` and `tracked_order` summaries (`order_id`, `status`, `restaurant_name`, optional `total`) enabling persistent **Track order** buttons across reloads.
