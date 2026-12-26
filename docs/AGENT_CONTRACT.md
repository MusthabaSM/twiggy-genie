# Twiggy Genie — Agent Contracts, Schema Conversion & Streaming Events

**Phase:** 5A + 5A.5 + 5B + 5C + **5B.6** (`feature/genie-agent`) · **Status:** Implemented & locally verified (`425/425` repo tests, `70/70` independent regressions; live Gemini free-tier calls across 5A.5 (`3/10`), 5B (`12/20`), and 5C (`8/12` across 2 runs) — [GEMINI_LIVE_VERIFICATION.md](GEMINI_LIVE_VERIFICATION.md), [AGENT.md](AGENT.md), [FRONTEND_API_CONTRACT.md](FRONTEND_API_CONTRACT.md), [AGENT_GUARDRAIL_REMEDIATION.md](AGENT_GUARDRAIL_REMEDIATION.md)). **Offline/local remediation complete**; live Gemini re-check, Neon `0003` migration, Vercel `AGENT_APPROVAL_KEY` deploy, and Phase 5D React UI remain pending.
**Source Modules:** [`backend/app/agent/contracts.py`](../backend/app/agent/contracts.py), [`backend/app/agent/events.py`](../backend/app/agent/events.py), [`backend/app/agent/schema_converter.py`](../backend/app/agent/schema_converter.py), [`backend/app/agent/prompts.py`](../backend/app/agent/prompts.py), [`backend/app/agent/errors.py`](../backend/app/agent/errors.py), [`backend/app/agent/state.py`](../backend/app/agent/state.py), [`backend/app/agent/constraints.py`](../backend/app/agent/constraints.py), [`backend/app/agent/approval.py`](../backend/app/agent/approval.py), [`backend/app/agent/orchestrator.py`](../backend/app/agent/orchestrator.py).

---

## 1. Tool Exposure & Safety Classification

- **`ALL_MANDATORY_MCP_TOOLS` (8 tools):** `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
- **`LLM_EXPOSED_MCP_TOOLS` (7 tools):** all tools **except `place_order`**. `place_order` is intentionally withheld from model declarations and reserved exclusively for the Phase 5B deterministic `ApprovalGate` after explicit user approval (and distinct second approval above `₹2,000.00`).
- **`MUTATING_MCP_TOOLS`:** `add_to_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` (`track_order` lazily advances simulated status in PostgreSQL).
- **`NON_IDEMPOTENT_MCP_TOOLS`:** `add_to_cart`, `place_order`, `cancel_order` — zero automatic retries in `McpToolClient`.

---

## 2. MCP → Gemini JSON Schema Conversion (All 8 Actual Schemas)

`mcp_tool_to_gemini_schema(tool: ToolSchemaSpec) -> ConversionReport` keeps the MCP server's Pydantic v2 JSON Schema as the single source of truth without importing `google.genai`.

- **Supported keywords preserved:** `type`, `format`, `description`, `enum`, `properties`, `required`, `items`, `minimum`, `maximum`, `minItems`, `maxItems`, `minLength`, `maxLength`, `pattern`.
- **Metadata/incompatible keywords stripped:** `$defs` (resolved inline with cycle detection), `$schema`, `$id`, `additionalProperties` (recorded in `dropped_keywords`), `title`, `default` (recorded in `dropped_keywords`), `examples`, and any unknown vendor keyword (recorded in `notes`; MCP remains authoritative server-side).
- **Nullable unions (JSON Schema 2020-12 / OpenAPI 3.1):** `anyOf: [<T>, null]` / `oneOf: [<T>, null]` convert to `"type": ["<t>", "null"]` (appending `null` to `enum` when present) instead of OpenAPI 3.0 `"nullable": true`, matching `google-genai`'s `parameters_json_schema` contract; untyped subschemas wrap in `anyOf: [<schema>, {"type": "null"}]`.
- **Pydantic v2 `Decimal` unions:** `anyOf: [number, pattern string]` collapses to `{"type": "string", "pattern": ...}` (or `["string", "null"]` when nullable) to preserve exact INR decimals, and records a transparency note.
- **Validation guarantee:** Every converted declaration satisfies `google.genai.types.FunctionDeclaration(**report.as_declaration_dict())`. Verified in `tests/test_agent_schema_conversion.py`.

| # | MCP Tool | LLM Exposed? | Properties | Required | Dropped Keywords | Conversion Notes |
|---:|---|---:|---|---|---|---|
| 1 | `search_restaurants` | Yes | 18 (`budget`, `city`, `cuisine`, `diet`, `exclude_allergens`, `limit`, `max_eta_minutes`, `max_price`, `max_spice_level`, `min_dish_rating`, `min_price`, `min_rating`, `min_spice_level`, `offset`, `open_only`, `quantity`, `query`, `veg_only`) | *(none)* | `additionalProperties`, `default` | 5 `Decimal` unions normalized to string: `min_price`, `max_price`, `budget`, `min_rating`, `min_dish_rating` |
| 2 | `get_menu` | Yes | 10 (`budget`, `compatible_only`, `diet`, `exclude_allergens`, `limit`, `max_price`, `offset`, `query`, `restaurant_id`, `veg_only`) | `restaurant_id` | `additionalProperties`, `default` | 2 `Decimal` unions normalized to string: `budget`, `max_price` |
| 3 | `add_to_cart` | Yes | 11 (`budget`, `diet`, `dish_id`, `exclude_allergens`, `max_eta_minutes`, `mode`, `preferences`, `quantity`, `replace_dish_id`, `reset_order_constraints`, `restaurant_id`) | *(none)* | `additionalProperties`, `default` | 1 `Decimal` union normalized to string: `budget` |
| 4 | `view_cart` | Yes | 5 (`budget`, `diet`, `exclude_allergens`, `max_eta_minutes`, `preferences`) | *(none)* | `additionalProperties`, `default` | 1 `Decimal` union normalized to string: `budget` |
| 5 | `preview_order` | Yes | 7 (`budget`, `delivery_address`, `diet`, `exclude_allergens`, `max_eta_minutes`, `preferences`, `special_instructions`) | *(none)* | `additionalProperties`, `default` | 1 `Decimal` union normalized to string: `budget` |
| 6 | `place_order` | **No** *(ApprovalGate only)* | 4 (`confirmation_id`, `delivery_address`, `extra_approval_confirmed`, `extra_approval_token`) | `confirmation_id` | `additionalProperties`, `default` | None (`uuid` format preserved) |
| 7 | `track_order` | Yes | 1 (`order_id`) | `order_id` | `additionalProperties` | None |
| 8 | `cancel_order` | Yes | 2 (`order_id`, `reason`) | `order_id` | `additionalProperties`, `default` | None |

**Limitation:** Because Gemini strips `additionalProperties` and `default`, unexpected extra arguments or missing server defaults are **not** relied upon on the model side — the MCP server validates every call strictly against its original closed Pydantic schema (`extra="forbid"`).

---

## 3. Typed Conversation Context & Secret Separation

- **`ConversationState` (9 states):** `IDLE`, `DISCOVERING`, `AWAITING_CLARIFICATION`, `AWAITING_SELECTION`, `CART_ACTIVE`, `AWAITING_CONFIRMATION`, `AWAITING_EXTRA_APPROVAL`, `ORDER_PLACED`, `TRACKING`.
- **`AgentTurnContext`:** Serializable state envelope designed for Phase 5B PostgreSQL persistence (`conversation_id`, `turn_id`, `user_id`, `user_message`, `state`, `constraints: ActiveConstraints`, `selected_restaurants: list[RestaurantRef]`, `selected_dishes: list[DishRef]`, `pending_clarification`, `pending_preview: PendingPreviewRef`, `pending_approval_vault: ServerPendingApprovalVault`, `active_order_id`, `cart_snapshot`, `tool_history`, `metrics: TurnMetrics`).
- **Server-only vault vs UI projection:**
  - `ServerPendingApprovalVault` holds raw `confirmation_id` and `extra_approval_token` with `Field(repr=False)`. It is **never** sent to the LLM, SSE frames, UI state, or logs.
  - `PendingPreviewRef` exposes only an opaque `preview_ref: UUID`, `cart_version`, `restaurant_id`, `restaurant_name`, `total`, `expires_at`, `requires_extra_approval`, `stage` (`initial` | `high_value`), and `threshold` (`2000.00`).
  - `AgentTurnContext.to_ui_safe_dict()` excludes `pending_approval_vault` and passes the serialized output through `redact_sensitive_payload(...)`.
- **`ApprovalGateDecision` (Phase 5B interface):** Deterministic gate actions (`allow_place_order`, `await_initial_approval`, `await_extra_approval`, `require_preview`, `invalidate_preview`, `deny`) with `source` restricted to `"ui_button" | "explicit_user_turn" | "server_policy"` so model-generated tool arguments never satisfy human consent.

---

## 4. Redaction & Payload Bounding

- **`ToolCallResponse` secret separation:** `data` is **always redacted and size-bounded** (safe by default for LLM/UI forwarding); `server_data` (`repr=False, exclude=True`) preserves the full unredacted, untruncated payload strictly for server-side Phase 5B `ApprovalGate` / vault extraction.
- **`redact_sensitive_payload(value)`:** Recursively replaces values under keys `authorization`, `api_key`, `apikey`, `bearer`, `confirmation_id`, `extra_approval_token`, `extra_approval_token_hash`, `password`, `password_hash`, `secret`, `token`, and `token_hash` (case-insensitive) with `"[REDACTED]"`, and runs string leaves through `app.core.logging.sanitize_text`.
- **`truncate_tool_payload(payload, max_chars)`:** Keeps JSON payloads within `AGENT_MAX_TOOL_RESULT_CHARS` (default `16000`). Builds each key atomically, tries progressively smaller list slices (`5, 3, 2, 1`) before dropping a list (never leaving stale `*_omitted_count` metadata), and records any dropped keys in `_dropped_keys`.

---

## 5. Fourteen Normalized Streaming Event Models (`AgentEvent`)

Every event inherits `BaseAgentEvent` (`conversation_id`, `turn_id`, `seq >= 0`, `timestamp` UTC) with `extra="forbid"` and `.to_sse()` returning a redacted frame (`id: <seq>\nevent: <type>\ndata: <json>\n\n`).

| Event `type` | Key Fields | Notes |
|---|---|---|
| `message_start` | `state`, `is_new_conversation` | Starts assistant SSE turn |
| `text_delta` | `text` | Incremental assistant text (never `thought=True` reasoning) |
| `tool_call_start` | `tool_call_id`, `tool_name`, `sanitized_args` | Arguments scrubbed via redactor |
| `tool_call_result` | `tool_call_id`, `tool_name`, `latency_ms`, `sanitized_summary`, `truncated` | Summary-only; excludes raw secrets |
| `tool_call_error` | `tool_call_id`, `tool_name`, `latency_ms`, `error_code`, `message`, `retryable` | Structured MCP/validation error |
| `cart_updated` | `cart: CartSnapshot` | Authoritative cart snapshot from `/mcp` |
| `clarification_required` | `clarification: PendingClarification` | One focused question + candidate IDs |
| `order_preview` | `preview: PendingPreviewRef`, `restaurant_*`, `items`, `subtotal`, `delivery_fee`, `platform_fee`, `tax`, `total`, `delivery_address`, `estimated_eta_minutes`, `approval_instructions` | Excludes raw `confirmation_id` & `extra_approval_token` |
| `approval_required` | `preview_ref`, `total`, `expires_at`, `prompt` | Standard approval (`<= ₹2,000.00`) |
| `extra_approval_required` | `preview_ref`, `total`, `threshold` (`2000.00`), `expires_at`, `prompt` | Distinct second approval (`total > ₹2,000.00`) |
| `order_placed` | `order_id`, `status` (`PLACED`), `restaurant_name`, `total`, `estimated_eta_minutes`, `delivery_address`, `extra_approval_confirmed`, `placed_at` | Emitted only after `place_order` succeeds |
| `usage` | `usage: TokenUsage`, `model_latency_ms`, `tool_latency_ms`, `tool_calls_succeeded`, `tool_calls_failed` | `cost_usd=None`, `cost_known=False` unless verified pricing exists |
| `error` | `code`, `message`, `retryable` | Sanitized turn-level error |
| `done` | `state`, `total_latency_ms`, `tool_calls_count` | Terminal turn frame |

*(Note: Earlier Phase 5 planning draft `CHAT_PROTOCOL.md` originally listed 12 event names; it has been reconciled to the 14 canonical discriminated Pydantic models above in `backend/app/agent/events.py`.)*

---

## 6. Prompt-Injection Boundary (`prompts.py`)

- `GENIE_SYSTEM_INSTRUCTION` encodes: mandatory MCP tool usage, `open_only=true` for immediately orderable food (Phase 3E `R091` finding), cross-turn constraint preservation (diet, Jain, allergens, budget, spice, ETA), `"under ₹X"` (`X - 0.01`) vs `"up to ₹X"` (`X`), one focused clarifying question, no silent substitution of absent named restaurants, explicit preview-before-approval and dual approval above `₹2,000.00`, and zero secret disclosure.
- `wrap_untrusted_catalog_data(payload, label=...)` wraps catalog strings in `<untrusted_catalog_data source="...">...</untrusted_catalog_data>`, sanitizes `label` to `[A-Za-z0-9_.-]+`, and neutralizes all case, whitespace, and attribute variants of opening/closing `untrusted_catalog_data` tags with a case-insensitive regex.
- Defense-in-depth: prompts reduce hallucination and social-engineering compliance, while deterministic server-side code inside `/mcp` enforces every rule derivable from its received inputs and database state (diet, allergens, closed shops, exact `Decimal` budget supplied, cart version, expiry, and `₹2,000.00` threshold). The agent remains responsible for faithfully translating natural-language intent into exact tool arguments (for example, turning `"under ₹300"` into `"299.99"`, since the server cannot infer strict-less-than intent if passed `"300.00"`).

---

## 7. Phase 5B Orchestration Protocols & Turn Guards

- **Pure protocols (`backend/app/agent/state.py`):** `ConversationStoreProtocol` (session load/create, `acquire_turn_lease(..., expected_version=...)`, `clear_pending_approval_on_edit`, `record_placed_order_atomic`, `consume_pending_approval_atomic`, `save_and_release_turn`, `release_turn_lease_on_error`, `list_sessions`, `get_session_detail`), `ApprovalVaultProtocol` (`encrypt_secret`/`decrypt_secret`), and `QuotaLimiterProtocol` (`acquire_request_slot`).
- **Concrete adapters (outside `app/agent/`):** `SqlAlchemyConversationStore` & `DatabaseQuotaLimiter` (`backend/app/services/agent_store.py`) and `FernetApprovalVault` (`backend/app/services/approval_vault.py`, UTF-8 byte `hmac.compare_digest`).
- **State transition table (`ALLOWED_TRANSITIONS`):** 9 states including `ORDER_PLACED`/`TRACKING → AWAITING_CONFIRMATION` (supports add + preview follow-up orders in one turn).
- **Turn-level guards (`orchestrator.py` + `constraints.py`):**
  - `TOOL_NOT_PERMITTED` — blocks `place_order` and unknown tools from LLM calls.
  - `READ_ONLY_TURN_GUARD` / `PREVIEW_ONLY_TURN_GUARD` — default-deny clause-level policy (`classify_turn_permissions()`) blocking `add_to_cart`, `preview_order`, `cancel_order`, or constraint changes unless affirmatively requested (mitigates Phase 5B live Turn 5 silent quantity-reduction and Phase 5B.5 negated/preview mutations).
  - `CONTRADICTORY_CONSENT` — rejects mixed `approval_action` + `user_message` consent independently inside `ApprovalGate` (paired with exclusive XOR `422` in `ChatStreamRequest`).
  - `CANCELLATION_NOT_AUTHORIZED` — blocks model-initiated `cancel_order` unless `is_cancellation_authorized()` detects affirmative user intent.
  - `REFERENCE_MISMATCH` — enforces `resolved_dish_id` on `add_to_cart` so the model cannot substitute a different dish when the user resolved an ordinal/reference.
  - `INVALID_TOOL_ARGUMENTS` — catches `ValueError` from `_safe_int_arg` on malformed numeric ETA/spice model arguments (validated unconditionally even when no active bound is set).
  - `REPEATED_TOOL_CALL` — breaks identical repeated call loops within a turn.
  - Unified `enforce_effective_constraints()` — applied across `search_restaurants`, `get_menu`, `add_to_cart`, and `preview_order` so looser model arguments never relax active `budget`, `max_eta_minutes`, `diet`, `exclude_allergens`, `city`, or `reset_order_constraints`.
  - Pre-dispatch deadline checks & prose verification — `has_budget_for_call()` executes immediately before `ApprovalGate`/MCP calls; once factual commerce tools run, step prose is buffered and checked by `_prose_contradicts_verified_facts()` before emission to SSE or `chat_messages`.
  - UTC normalization — `_as_aware_utc`, `_parse_iso_dt`, and `_canonical_binding` convert aware datetimes with `.astimezone(UTC)` so Fernet approval bindings and RPM buckets agree across `UTC`, `Asia/Kolkata`, and `America/Los_Angeles` PG sessions, distinct from the `America/Los_Angeles` daily RPD reset bucket (ADR-018/ADR-019).
- **Authoritative payloads:** Approval checks, `place_order` result parsing, `CartSnapshot.model_validate`, and post-write reconciliation prefer untruncated `ToolCallResponse.server_data` over truncated LLM-safe `data`.
