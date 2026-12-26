# Twiggy Genie — Chat & SSE Streaming Protocol (Phase 5 Design)

**Status:** Phase 5B + 5C + **5B.6 implemented & locally verified** on `feature/genie-agent` (`425/425` repo tests, `70/70` independent regressions, real loopback Uvicorn TCP + disposable PG 18 + bounded live Gemini SSE run; [AGENT_GUARDRAIL_REMEDIATION.md](AGENT_GUARDRAIL_REMEDIATION.md)). Neon `0003` migration, Vercel `AGENT_APPROVAL_KEY` deployment, live Gemini re-check, and Phase 5D React UI remain pending.
**Related:** [FRONTEND_API_CONTRACT.md](FRONTEND_API_CONTRACT.md), [AGENT.md](AGENT.md), [AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md), [AGENT_CONTRACT.md](AGENT_CONTRACT.md), [REQUIREMENTS.md](REQUIREMENTS.md), [DEPLOYMENT.md](DEPLOYMENT.md)

---

## 1. HTTP Endpoints

All endpoints require `Authorization: Bearer <token>` (shared `get_current_user` dependency — works identically for signup/login tokens and `POST /api/eval/token` tokens). Missing/invalid/expired/revoked tokens return HTTP `401` with `WWW-Authenticate: Bearer`.

| Method | Path | Purpose | Ownership |
|---|---|---|---|
| `POST` | `/api/chat/stream` | Execute one user turn (message and/or UI `approval_action`) and stream typed SSE events | Creates conversation if `conversation_id` omitted; otherwise scoped to `user_id` (`404 SESSION_NOT_FOUND`) |
| `GET` | `/api/chat/sessions` | List authenticated user's chat sessions (paginated `limit`/`offset`, `updated_at DESC, id DESC`, includes `created_at`) | Strictly `user_id`-scoped |
| `GET` | `/api/chat/sessions/{conversation_id}` | Load UI-safe session state, `pending_preview`, constraints & paginated messages (**zero `tool_audit`, zero ciphertexts**) | Strictly `user_id`-scoped (`404` for missing or foreign) |
| `GET` | `/api/chat/sessions/{conversation_id}/messages` | Paginated chronological messages (`seq ASC`, scrubbed of internal/provider keys) | Strictly `user_id`-scoped (`404` for missing or foreign) |

### `POST /api/chat/stream` Request Schema

```json
{
  "conversation_id": "optional-uuid",
  "message": "optional non-empty string (<= 2000 chars)",
  "approval_action": {
    "type": "confirm_order | confirm_high_value | reject_preview",
    "preview_ref": "uuid-from-order_preview-event"
  },
  "client_request_id": "optional correlation id (<= 64 safe chars)"
}
```
- **Exclusive XOR rule (Phase 5B.6):** Provide **exactly one** of non-empty `message` or `approval_action` (`extra="forbid"`; neither or both returns HTTP `422 VALIDATION_ERROR`). `ApprovalGate` independently rejects mixed text + action with `CONTRADICTORY_CONSENT`.
- Never accept `user_id`, `confirmation_id`, `extra_approval_token`, `total`, or `approved_override` from the browser! The server reads confirmation secrets exclusively from its encrypted `chat_sessions` vault bound to `preview_ref`.

### SSE Transport Headers (Proxy & Vercel Safe)
- `Content-Type: text/event-stream; charset=utf-8`
- `Cache-Control: no-cache, no-store, no-transform`
- `Connection: keep-alive`
- `X-Accel-Buffering: no`
- `X-Request-ID: <correlation-id>`

Wire framing (authoritative `BaseAgentEvent.to_sse()` in `backend/app/agent/events.py`):
```text
id: 1
event: text_delta
data: {"conversation_id":"...","turn_id":"...","seq":1,"timestamp":"...","type":"text_delta","text":"I found 4 open options under ₹300."}

: keep-alive

```
- Periodic `: keep-alive` SSE comments every `15s` during upstream LLM waits keep intermediaries from closing idle streams.
- Total turn budget capped well below Vercel Fluid Compute's `300s` default `maxDuration` (per-LLM-call timeout `30s`, max `8` tool steps, total turn deadline `120s`).

---

## 2. Typed SSE Event Catalog (14 Canonical Events — Matches `app.agent.events`)

Every JSON `data` payload includes envelope fields: `conversation_id: UUID`, `turn_id: UUID`, `seq: int` (`>= 0`, monotonic per turn), `timestamp: ISO-8601 UTC`, and discriminator `type: str`.

| Event `type` | Payload Fields (Beyond Envelope) | UI Action / Purpose |
|---|---|---|
| `message_start` | `state: ConversationState`, `is_new_conversation: bool` | Initialize/sync chat header & state badge |
| `text_delta` | `text: str` | Append streamed assistant text safely (escaped plain text, no raw HTML) |
| `tool_call_start` | `tool_call_id: str`, `tool_name: str`, `sanitized_args: dict` | Show live spinner badge in Tool Activity Panel |
| `tool_call_result` | `tool_call_id: str`, `tool_name: str`, `latency_ms: int`, `sanitized_summary: dict`, `truncated: bool`, `structured_data: dict \| None` | Update badge to success with duration & summary; optional allowlisted `search_results`/`menu_results` card data (zero descriptions/secrets) |
| `tool_call_error` | `tool_call_id: str`, `tool_name: str`, `latency_ms: int`, `error_code: str`, `message: str`, `retryable: bool` | Update badge to error with structured MCP code |
| `cart_updated` | `cart: CartSnapshot` (includes `order_constraints`, `version`, `eta_minutes`, `remaining_budget`, `constraint_issues`) | Update Live Cart Panel immediately after mutations/checkout |
| `clarification_required` | `clarification: PendingClarification` (`question`, `reason`, `candidate_ids`) | Render focused clarification prompt & quick-pick candidates |
| `order_preview` | `preview: PendingPreviewRef`, `restaurant_id`, `restaurant_name`, `items`, `subtotal`, `delivery_fee`, `platform_fee`, `tax`, `total`, `delivery_address`, `estimated_eta_minutes`, `approval_instructions` | Render itemized preview card (**no raw `confirmation_id` or `extra_approval_token`**) |
| `approval_required` | `preview_ref: UUID`, `total: Decimal`, `expires_at: datetime`, `prompt: str` | Render explicit **Approve / Reject** controls (`total <= ₹2,000.00`) |
| `extra_approval_required` | `preview_ref: UUID`, `total: Decimal`, `threshold: Decimal` (`2000.00`), `expires_at: datetime`, `prompt: str` | Render distinct second high-value confirmation step (`total > ₹2,000.00`) |
| `order_placed` | `order_id: UUID`, `status: "PLACED"`, `restaurant_name`, `total`, `estimated_eta_minutes`, `delivery_address`, `extra_approval_confirmed`, `placed_at` | Display order confirmation card & link to Order Tracker |
| `usage` | `usage: TokenUsage`, `model_latency_ms`, `tool_latency_ms`, `tool_calls_succeeded`, `tool_calls_failed` | Record token/latency metadata (`cost_known=false` when pricing unverified) |
| `error` | `code: str`, `message: str`, `retryable: bool` | Show actionable error banner & state-reconciliation guidance |
| `done` | `state: ConversationState`, `total_latency_ms: int`, `tool_calls_count: int` | Close stream cleanly & unlock composer |

*(Note: Rich restaurant card lists and order timeline refreshes in Phase 5C/5D either derive from REST `GET /api/orders/{id}` + `cart_updated` or require adding explicit typed models to `app.agent.events` first — do not invent undocumented wire names in the frontend.)*

---

## 3. Strict Redaction & Untrusted-Content Rules

Never emit in **any** SSE event, `chat_messages` row, `tool_audit_logs` row, or browser log:
1. Raw `Authorization` / bearer tokens or token hashes
2. Raw `confirmation_id` (UI uses non-secret `preview_ref` only)
3. Raw `extra_approval_token` or `extra_approval_token_hash`
4. Hidden model thinking/reasoning blocks or raw system prompts
5. Database connection URLs, SQL text, stack traces, or internal exception messages
6. Another user's session, cart, confirmation, or order details

All restaurant names, dish names, descriptions, and `special_instructions` are rendered as **plain escaped text** (never `dangerouslySetInnerHTML`, never injected into raw HTML/markdown script tags).

---

## 4. Error Taxonomy & Retry Semantics

| Error Code | Retryable? | Meaning |
|---|---|---|
| `UNAUTHENTICATED` (HTTP `401`) | No | Prompt re-login or new `/api/eval/token` |
| `SESSION_NOT_FOUND` (HTTP `404`) | No | Session missing or belongs to another user |
| `TURN_CONFLICT` (HTTP `409`) | Yes (after brief wait) | Previous turn on this session is still running, or snapshot version changed concurrently before lease acquisition |
| `APPROVAL_EXPIRED` | No (re-preview) | Pending preview expired (cleanup committed to DB before raising); ask for fresh preview |
| `APPROVAL_MISMATCH` | No (refresh) | `preview_ref` invalid, wrong stage (`confirm_order` vs `confirm_high_value`), or superseded by cart/constraint change |
| `PREVIEW_ONLY_TURN_GUARD` / `READ_ONLY_TURN_GUARD` / `INVALID_TOOL_ARGUMENTS` / `CONTRADICTORY_CONSENT` / `CANCELLATION_NOT_AUTHORIZED` / `REFERENCE_MISMATCH` | No | Phase 5B/5B.6 deterministic turn-level tool execution & consent guards preventing silent mutation, mixed consent, unauthorized cancellation, dish substitution, or malformed numeric args |
| `PROVIDER_RATE_LIMITED` | Yes (later) | Shared DB quota bucket (`12 RPM / 450 RPD / 6 RPM per user`) reached; fail fast without retries |
| `PROVIDER_TIMEOUT` / `PROVIDER_UNAVAILABLE` | Conditional — **reconcile first** if any write tool ran | Upstream LLM timeout/5xx. **Does NOT guarantee the cart/order is untouched** when a prior tool call (e.g., `add_to_cart`, `cancel_order`, `place_order`) already committed earlier in the turn. The UI must refresh authoritative state (`GET /api/cart`, `GET /api/orders`, `GET /api/chat/sessions/{id}`) before offering retry. |
| `TOOL_STEP_LIMIT_EXCEEDED` | No (rephrase) | Turn hit 8-step safety cap without completing |
| Commerce error codes (`DIET_VIOLATION`, `ALLERGEN_VIOLATION`, `BUDGET_EXCEEDED`, `CLOSED_RESTAURANT`, `CART_MODIFIED`, `CANCELLATION_NOT_ELIGIBLE`, etc.) | No | Passed through verbatim from `/mcp` structured error envelope |

- **Disconnect handling:** If the SSE connection drops mid-stream after a non-idempotent write (`add_to_cart`, `place_order`), the UI **must NOT auto-replay** the request — it reloads `GET /api/chat/sessions/{id}` and `GET /api/cart` (or `GET /api/orders`) first to show authoritative DB state.

---

## 5. Frontend Component Mapping (Phase 5D)

| UI Component | Consumed Events / Endpoints |
|---|---|
| `AuthPage` | `POST /api/auth/signup`, `/login`, or `/api/eval/token` (demo helper); `GET/PATCH /api/profile` |
| `ChatPane` | `POST /api/chat/stream` (`message_start`, `text_delta`, `clarification_required`, `usage`, `error`, `done`) |
| `ToolTracePanel` | `tool_call_start`, `tool_call_result`, `tool_call_error` (collapsible sanitized args, latency, ok/error code) |
| `CartPanel` | `GET /api/cart` + `cart_updated` (items, quantities, `order_constraints`, total, `remaining_budget`, ETA, `version`) |
| `ApprovalModal / Card` | `order_preview`, `approval_required` (`total <= ₹2,000.00`), `extra_approval_required` (distinct second step `total > ₹2,000.00`) |
| `OrderTrackerPanel` | `order_placed`, `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel` |

---

## 6. Acceptance Tests (Phases 5C & 5D)

1. Unauthenticated `POST /api/chat/stream` returns HTTP `401` with `WWW-Authenticate: Bearer`.
2. Foreign `conversation_id` returns identical HTTP `404 SESSION_NOT_FOUND` (no user leak).
3. SSE stream emits valid headers (`no-store`, `X-Accel-Buffering: no`), monotonic `seq`, and always ends cleanly with `done` (or `error` then `done`).
4. Full mocked streaming turn emits `message_start → tool_call_start → tool_call_result → text_delta → usage → done` with zero raw secrets/tokens/`confirmation_id` anywhere in the wire payload.
5. `approval_action` for `₹2,000.00` places on first click; `₹2,001.00` emits `extra_approval_required` on first click and places only on second distinct click with matching `preview_ref`.
6. Reloading `GET /api/chat/sessions/{id}` restores full sanitized conversation without raw secrets; competing concurrent turn returns `409 TURN_CONFLICT`.
7. Incognito UI check verifies streaming chat, tool trace, live cart, dual-step modal, order timeline, and safe error recovery without full-page reloads.


## Phase 5D.2.1 Additive Contract Update (2026-12-25)

- **`ToolCallResultEvent.structured_data`:** Search and menu projections now include an optional, server-computed, ID-free `summary_text` string scoped strictly to the returned subset (never claiming global fastest/cheapest when `has_more` is true or `total` exceeds shown kitchens).
- **`ToolCallErrorEvent.details`:** Optional `dict[str, Any] | None = None` carrying redacted, allowlisted diagnostic context (e.g., `projected_total`, `budget`, `over_by`, `attempted_quantity`, verified `preserved_quantity` / `preserved_total` on `BUDGET_EXCEEDED`). Verbatim `TextDeltaEvent` text remains unchanged for external/plain-text SSE callers.
- **`chat_messages.structured_payload`:** Existing JSON column now persists bounded, scrubbed UI-restoration state (`recommendations` latest 4, `tool_activity` max 10, `conversational_summary`, and `error_meta`) with zero schema migrations. `agent_store._scrub_public` explicitly strips secret keys (`confirmation_id`, `extra_approval_token`, `thought_signature`, `reasoning`, `token`, `bearer`, `authorization`, `password`, `api_key`, `secret`).
- **Phase 5D.3 `OrderPreviewEvent` extensions (optional, UI-safe):** `city?`, `uses_city_fallback?`, `effective_budget?`, `remaining_budget?`, `effective_diet?`, `excluded_allergens?`, `order_constraints?`, `special_instructions?`, persisted safely under `chat_messages.structured_payload["order_preview"]` (zero raw `confirmation_id` or `extra_approval_token`). Typed `"confirm"` replies emitting `extra_approval_required` or `order_placed` synchronize directly with `CheckoutContext`. Synthetic backend action markers (`[action:confirm_order]`, `[action:confirm_high_value]`, `[action:reject_preview]`) render friendly customer labels on reload without altering user-authored text.
