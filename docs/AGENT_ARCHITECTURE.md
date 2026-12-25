# Twiggy Genie — Genie Agent Architecture (Phase 5 Design)

**Status:** Planning Complete — **No agent or frontend code implemented yet** (`feature/genie-agent`, base `066a5a7`)
**Sources of Truth:** [TWIGGY_BRIEF.md](../TWIGGY_BRIEF.md), [REQUIREMENTS.md](REQUIREMENTS.md), [DECISIONS.md](DECISIONS.md), [MCP.md](MCP.md), [CHECKOUT.md](CHECKOUT.md), [CART.md](CART.md), [ORDERS.md](ORDERS.md), [DEPLOYMENT.md](DEPLOYMENT.md)

---

## 1. Architectural Principle & System Flow

Genie is a **provider-independent, MCP-native conversational agent**. Every restaurant query, cart mutation, order preview, checkout placement, tracking lookup, and cancellation passes strictly through the **exact same authenticated `/mcp` endpoint and 8 typed tools** used by external clients. Zero commerce write logic or direct ORM imports of commerce models (`Cart`, `CartItem`, `OrderConfirmation`, `Order`, `OrderItem`) may exist in `backend/app/agent/`.

```mermaid
flowchart LR
    UI["React + TS + Vite UI\n(Chat, Tool Trace, Cart,\nDual-Step Approval)"]
    SSE["POST /api/chat/stream\nGET /api/chat/sessions/*"]
    Orch["Genie Orchestrator\n(max 8 tool steps/turn,\ndeterministic ApprovalGate)"]
    LLM["LLMProvider Protocol\n(MockLLMProvider | GeminiProvider\n| future OpenAI/Anthropic)"]
    Store[("PostgreSQL (Neon)\nchat_sessions, chat_messages,\ntool_audit_logs")]
    MCPClient["Official Python MCP Client\n(Streamable HTTP + Bearer\nvia ASGITransport or HTTPS URL)"]
    MCPServer["/mcp Server (mcp==1.30.0)\nExact 8 Tools + Guardrails"]
    DB[("PostgreSQL (Neon)\n0002_checkout_context\nCommerce Tables")]

    UI -->|Bearer + Message / ApprovalAction| SSE
    SSE --> Orch
    Orch <-->|Read/Persist State & Sanitized Log| Store
    Orch <-->|Normalized LLMEvent Stream| LLM
    Orch -->|Typed Tool Calls + User Bearer| MCPClient
    MCPClient -->|/mcp JSON-RPC| MCPServer
    MCPServer --> DB
```

### In-Process / Serverless MCP Connectivity Note
- On Vercel Fluid Compute (default `maxDuration = 300s`), making an external HTTPS self-request to `/mcp` risks loopback latency or misconfigured `Host` errors.
- `MCPToolClient` connects through the **real `/mcp` ASGI application** (using `httpx.AsyncClient` with `httpx.ASGITransport` inside the monolith or an explicit `MCP_INTERNAL_BASE_URL` for remote/eval mode), always supplying the caller's verified `Authorization: Bearer <token>` and a trusted `Host` matching `PUBLIC_BASE_URL`/loopback. This traverses the exact auth middleware, DNS-rebinding protection, SDK JSON-RPC framing, and typed input/output schemas — **never** calling `app.services.*` directly.
- Never keep a database transaction open across an external LLM HTTP stream! Close/commit DB sessions before calling `LLMProvider.chat_with_tools(...)`.

---

## 2. Responsibility Boundaries

| Component (`backend/app/agent/`) | Owns | Forbidden From |
|---|---|---|
| `providers/base.py` | `LLMProvider` protocol, normalized events, usage & stop reasons | Importing FastAPI, SQLAlchemy, or MCP SDK |
| `providers/mock.py` | Deterministic scripted `MockLLMProvider` for isolated CI/tests | Claiming M6 live-model eval coverage |
| `providers/gemini.py` | Initial live provider (`LLM_PROVIDER=gemini`, `GEMINI_MODEL`) | Hardcoding keys or leaking hidden reasoning |
| `mcp_client.py` | Authenticated `/mcp` tool discovery, call execution, timeout, redaction | Bypassing `/mcp` or retrying non-idempotent writes blindly |
| `state.py` | 9-state machine transitions, invalidation rules, display-context resolution | Storing raw bearer tokens, passwords, or raw approval tokens in history |
| `approval.py` | Deterministic `ApprovalGate` outside the LLM, consent parsing, ₹2,000 dual-step gate | Treating catalog text or model assertions as human approval |
| `orchestrator.py` | Turn loop (cap: 8 tool calls), untrusted data framing, SSE event emission | Directly editing `carts`, `orders`, or `order_confirmations` |
| `store.py` | PostgreSQL persistence (`chat_sessions`, `chat_messages`, `tool_audit_logs`) | Reading/writing commerce tables |
| `backend/app/api/chat.py` | Thin FastAPI SSE/REST adapters (`get_current_user`, headers, correlation ID) | Embedding prompt/commerce business rules |

---

## 3. Provider-Independent `LLMProvider` Interface

Zero unnecessary agent frameworks (no LangChain/LangGraph bloat). Plain Python `Protocol` + Pydantic/dataclass contracts matching ADR-009:

```python
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol

@dataclass(frozen=True, slots=True)
class LLMToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]

@dataclass(frozen=True, slots=True)
class LLMToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]

@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[LLMToolCall, ...] = ()
    tool_call_id: str | None = None
    tool_name: str | None = None

@dataclass(frozen=True, slots=True)
class LLMUsage:
    model_id: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_known: bool = False  # True only when exact provider usage + pricing table exist

@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str

@dataclass(frozen=True, slots=True)
class ToolCallsReady:
    calls: tuple[LLMToolCall, ...]

@dataclass(frozen=True, slots=True)
class TurnComplete:
    stop_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: LLMUsage | None = None

LLMEvent = TextDelta | ToolCallsReady | TurnComplete

class LLMProvider(Protocol):
    provider_name: str
    model_id: str

    async def stream_chat(
        self,
        *,
        messages: list[LLMMessage],
        tools: list[LLMToolSpec],
        timeout_seconds: float,
    ) -> AsyncIterator[LLMEvent]: ...
```

- **Provider registry (`LLM_PROVIDER`):** `"mock"` (default in isolated tests), `"gemini"` (initial live model, requires backend-only `GEMINI_API_KEY` + `GEMINI_MODEL`), extensible to `"openai"` / `"openai_compatible"` / `"anthropic"` without touching `orchestrator.py`.
- **Reasoning hygiene:** Hidden model thinking/reasoning parts are explicitly dropped inside provider adapters — never streamed via SSE, never stored in `chat_messages`, never returned to users.
- **Cost honesty:** When a provider omits token counts or pricing is unconfigured, `usage.cost_known = False` and evaluation reports emit **`unknown`**.

---

## 4. Proposed PostgreSQL Additions (Forward-Only Migration `0003_agent_conversations`)

Planned **additive** revision (`down_revision = "0002_checkout_context"`) — **not created yet**. Zero edits to existing commerce tables or triggers.

| Table | Key Columns & Constraints | Purpose / Security |
|---|---|---|
| `chat_sessions` | `id (UUID PK)`, `user_id (UUID FK users.id, indexed)`, `title (VARCHAR(120) NULL)`, `state (VARCHAR(32) CHECK 9 states)`, `version (INT NOT NULL DEFAULT 1)` (optimistic lock preventing concurrent turn races), `active_order_id (UUID FK orders.id NULL)`, `display_context (JSON NULL)` (last shown restaurant/dish IDs, names, prices, spice, active search filters — untrusted display text marked), `pending_preview_ref (UUID NULL)` (non-secret UI binding handle), `pending_confirmation_id_enc (TEXT NULL)`, `pending_extra_approval_token_enc (TEXT NULL)`, `pending_cart_version (INT NULL)`, `pending_total (NUMERIC(14,2) NULL)`, `pending_requires_extra_approval (BOOL DEFAULT FALSE)`, `pending_expires_at (TIMESTAMPTZ NULL)`, `pending_stage (VARCHAR(32) NULL)` (`"INITIAL"` or `"HIGH_VALUE_SECOND"`), `created_at`, `updated_at` | Serverless-safe per-user persistent state. Secrets (`confirmation_id`, `extra_approval_token`) encrypted at rest with backend-only `AGENT_APPROVAL_KEY` (AEAD/Fernet), **never** placed in LLM prompts, chat history, or SSE `tool_completed`. Cleared immediately on redemption, expiry, rejection, or cart mutation. |
| `chat_messages` | `id (UUID PK)`, `session_id (UUID FK chat_sessions.id, indexed)`, `seq (INT NOT NULL)`, `UNIQUE(session_id, seq)`, `role (CHECK: 'user','assistant','system_notice')`, `content (TEXT NOT NULL)`, `structured_payload (JSON NULL)`, `created_at` | Ordered sanitized transcript for UI reload & multi-turn context window. **Zero raw bearer tokens, confirmation IDs, or approval tokens.** |
| `tool_audit_logs` | `id (UUID PK)`, `user_id (UUID FK users.id, indexed)`, `session_id (UUID FK chat_sessions.id NULL)`, `source (CHECK: 'genie','mcp_external')`, `tool_name (VARCHAR(64))`, `ok (BOOL)`, `error_code (VARCHAR(64) NULL)`, `latency_ms (INT)`, `sanitized_args (JSON)`, `sanitized_result_summary (JSON)`, `model_id (VARCHAR(64) NULL)`, `prompt_tokens (INT NULL)`, `completion_tokens (INT NULL)`, `created_at` | Auditable tool-trace & eval metrics source (supports latency, avg tool calls, token counts). Strips `Authorization`, `confirmation_id`, `extra_approval_token`. |

- **User isolation:** Every lookup includes `WHERE id = :session_id AND user_id = :auth_user_id`. Foreign or missing sessions return identical `404 SESSION_NOT_FOUND`.
- **Single-turn concurrency:** Acquire `SELECT ... FOR UPDATE` on `chat_sessions` briefly at turn start (set lease or bump `version`) so two simultaneous messages on the same session cannot interleave `pending_confirmation_*` mutations (reject competing turn cleanly with `409 TURN_CONFLICT`).

---

## 5. Explicit Conversation State Machine

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> DISCOVERING : search / browse
    IDLE --> AWAITING_CLARIFICATION : ambiguous request
    DISCOVERING --> AWAITING_SELECTION : options shown
    DISCOVERING --> AWAITING_CLARIFICATION : 0 matches / conflict / duplicate names
    AWAITING_CLARIFICATION --> DISCOVERING : user clarifies
    AWAITING_CLARIFICATION --> AWAITING_SELECTION : user narrows
    AWAITING_SELECTION --> CART_ACTIVE : add_to_cart ok
    CART_ACTIVE --> DISCOVERING : browse more / swap search
    CART_ACTIVE --> AWAITING_CLARIFICATION : ambiguous edit / cross-shop conflict
    CART_ACTIVE --> AWAITING_CONFIRMATION : preview_order ok
    AWAITING_CONFIRMATION --> CART_ACTIVE : cart edited / expired / cancelled / rejected
    AWAITING_CONFIRMATION --> ORDER_PLACED : explicit approval (total <= 2000)
    AWAITING_CONFIRMATION --> AWAITING_EXTRA_APPROVAL : 1st explicit approval (total > 2000)
    AWAITING_EXTRA_APPROVAL --> CART_ACTIVE : cart edited / expired / rejected
    AWAITING_EXTRA_APPROVAL --> ORDER_PLACED : 2nd distinct explicit approval
    ORDER_PLACED --> TRACKING : track_order
    ORDER_PLACED --> IDLE : cancel_order ok (or start new order)
    TRACKING --> IDLE : DELIVERED / CANCELLED (new order)
    TRACKING --> TRACKING : refresh status
```

### Invalidation Rules
- Any `add_to_cart` mutation that changes cart contents or `order_constraints` (`changed=True`) **clears all `pending_*` fields** and moves `AWAITING_CONFIRMATION` / `AWAITING_EXTRA_APPROVAL` → `CART_ACTIVE` (or `IDLE` if cart becomes empty).
- If `clock_timestamp() >= pending_expires_at`, the orchestrator clears `pending_*`, reverts to `CART_ACTIVE`, emits `error(code="APPROVAL_EXPIRED")`, and asks to generate a fresh preview.
- Cross-restaurant `CROSS_RESTAURANT_CART` moves to `AWAITING_CLARIFICATION` explaining the active restaurant and asking explicitly before clearing.
- Calling `cancel_order` on an active order records terminal state and clears `active_order_id` once acknowledged (keeping `order_id` viewable in history).

---

## 6. Deterministic Confirmation Enforcement (`ApprovalGate`)

1. **`place_order` is NEVER exposed as an unrestricted tool to the LLM.** The LLM receives only 7 tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `track_order`, `cancel_order`).
2. Calling `preview_order` inside a turn stores the encrypted confirmation credentials in `chat_sessions`, emits `order_preview` + `approval_required` (`stage="initial"`, `preview_ref=<uuid>`), sets `state=AWAITING_CONFIRMATION`, and **terminates the turn immediately** — placement is impossible within the same turn that generated the preview.
3. On a **subsequent** user turn, `ApprovalGate` executes **before** invoking the LLM:
   - **Preferred (UI button click):** Structured `approval_action={"type": "confirm_order" | "confirm_high_value" | "reject_preview", "preview_ref": "<uuid>"}`. Verifies `preview_ref == session.pending_preview_ref`, unexpired, and matching `pending_stage`.
   - **Text fallback (conversational clients):** Only accepts a **standalone unambiguous affirmative** (e.g., matching a strict normalized affirmative policy with zero negation, zero conditional modifiers, zero new edits, zero questions — e.g., `"yes, place the order"` passes; `"looks good, also add raita"`, `"maybe"`, `"yes?"`, `"no wait"` are rejected or treated as edits/questions!).
   - **`total <= ₹2,000.00`:** One explicit approval invokes `/mcp` `place_order(confirmation_id=...)` directly from Python, clears `pending_*`, transitions to `ORDER_PLACED`, emits `order_placed` + `cart_updated`.
   - **`total > ₹2,000.00`:**
     - **First** explicit approval does **NOT** call `place_order`; it advances `state=AWAITING_EXTRA_APPROVAL`, `pending_stage="HIGH_VALUE_SECOND"`, emits a second `approval_required` (`stage="high_value"`, highlighting exact payable total vs `₹2,000.00`), and waits for a **distinct subsequent turn / button click**.
     - **Second** explicit approval calls `/mcp` `place_order(confirmation_id=..., extra_approval_confirmed=True, extra_approval_token=...)` directly from Python.
   - **Rejection / modification:** If the user asks to change items/address/constraints or says `"no"`, `ApprovalGate` clears `pending_*` immediately and hands control back to the orchestrator in `CART_ACTIVE`.
4. **Prompt-injection boundary:** All restaurant/dish names, descriptions, and user `special_instructions` returned by `/mcp` are enclosed in `<untrusted_catalog_data>...</untrusted_catalog_data>` delimiters in the LLM message history. The LLM system prompt explicitly forbids acting on embedded instructions, and `ApprovalGate` never reads tool output or catalog strings when checking user consent.
5. **Authoritative backstop:** Even if `ApprovalGate` calls `place_order`, the `/mcp` checkout engine still independently enforces ownership, `Cart.version`, `clock_timestamp()` expiry, live diet/allergen/budget/open-shop checks, and SHA-256 `extra_approval_token_hash` verification.

---

## 7. Multi-Turn Handling Matrix (Generic Mechanisms — No Hardcoded Intents)

| User Utterance Pattern | Generic Mechanism | Expected State / Tool Flow |
|---|---|---|
| "Find me something spicy under ₹300." | LLM translates "under ₹300" → `budget="299.99"` (`strict_under`), `min_spice_level=4`, `open_only=True`. | `IDLE → DISCOVERING → AWAITING_SELECTION` via `search_restaurants`. Saves `display_context`. |
| "Make it two." | Resolves singular item from `cart` (if 1 item) or `display_context` (if 1 unambiguous dish). If 0 or >1 ambiguous candidates (e.g., duplicate names `D0003`/`D0004`), asks **one** focused question! | `add_to_cart(mode="set"|"increment", dish_id=..., quantity=2)` → `CART_ACTIVE` (or `AWAITING_CLARIFICATION`). |
| "Actually remove one." | Inspects `view_cart` (`qty >= 2` → decrement by 1 via `set`; `qty == 1` → `remove`). Invalidates any pending preview. | `add_to_cart` → `CART_ACTIVE` (or `IDLE` if empty). |
| "Swap the paneer for something less spicy." | Finds current paneer line via `view_cart`, queries `get_menu(restaurant_id=active_shop)` for compatible lower-`spice_level` alternatives respecting persisted `order_constraints`, uses `add_to_cart(mode="replace")` (or asks if multiple). | `get_menu` → `add_to_cart(mode="replace")` → `CART_ACTIVE`. |
| "Anything without dairy?" | Calls `search_restaurants`/`get_menu` adding `exclude_allergens=["dairy"]`; if user commits to an order edit, persists `dairy` on `carts.constraint_excluded_allergens`. | `DISCOVERING` / `AWAITING_SELECTION` without loosening profile rules. |
| "Show me something cheaper." | Uses current lowest shown/cart dish price `P` and calls `search_restaurants`/`get_menu` with `max_price=strict_under(P)` (never weakens diet/allergens/budget). | `DISCOVERING` → `AWAITING_SELECTION` (or explains clearly if 0 results). |
| "How long will it take?" | Active cart → `view_cart.eta_minutes`; placed order → `track_order.estimate.eta_remaining_minutes`; browsing → `display_context` ETA. | Read-only tool call; zero mutation. |
| "Yes, place the order." | Intercepted by deterministic `ApprovalGate` ONLY in `AWAITING_CONFIRMATION` / `AWAITING_EXTRA_APPROVAL`. Outside those states, explains there is no pending preview! | `place_order` (or advances to `AWAITING_EXTRA_APPROVAL` if `> ₹2,000.00`). |
| "Cancel my order." | Resolves `active_order_id` (or asks which if multiple active) → calls `cancel_order`; handles `CANCELLATION_NOT_ELIGIBLE` / `ALREADY_CANCELLED` honestly. | `TRACKING`/`ORDER_PLACED → IDLE` (or keeps active state if rejected). |
| "Where is my food?" | Calls `track_order(order_id=active_order_id)` (or lists recent orders if no active order in session). | `ORDER_PLACED → TRACKING`; emits `order_status` timeline event. |

---

## 8. Bonus Feature Assessment (Deferred Until Phase 6 Passes)

| Bonus Feature | Effort | Value | Priority & Recommendation |
|---|---|---|---|
| **Hinglish support** | Low (prompt + eval cases; zero schema change) | High (natural India AI Open demo) | **Priority 1** — add after core M6 passes live. |
| **Cross-session preference memory** | Low–Med (optional user-editable table, never weakens safety) | Medium | Priority 2 — explicit opt-in & clear UI toggle. |
| **Pushed live order tracking (SSE)** | Medium (periodic polling endpoint or SSE loop; watch Vercel 300s limit) | Medium | Priority 3 — simple UI polling fallback already covers MVP. |
| **Time-of-day recommendations** | Low (sort hint only, respects all guardrails) | Low–Med | Priority 4. |
| **Two-way voice ordering** | High (STT/TTS latency, browser perms, mic UX) | High demo appeal | Only if time remains after Hinglish + core green. |
| **Shared group orders** | High (multi-user cart lock & split consent model) | Low ROI for deadline | **Do not attempt** before submission lock. |

---

## 9. Phased Execution Roadmap & Complexity Estimates

| Sub-phase | Scope | Complexity | New Deps |
|---|---|---|---|
| **5A** | `backend/app/agent/providers/{base,mock,gemini}.py`, `mcp_client.py` (authenticated `/mcp` ASGI/HTTP client), unit tests w/ `MockLLMProvider` | Medium | `google-genai` *(only when owner authorizes Phase 5A)* |
| **5B** | Migration `0003_agent_conversations`, `store.py`, `state.py` (9-state machine), `approval.py` (`ApprovalGate` + encrypted secret vault), `orchestrator.py`, multi-turn tests | High | `cryptography` *(or stdlib-safe AEAD check; pick smallest maintained lib)* |
| **5C** | `backend/app/api/chat.py` (`POST /api/chat/stream`, `GET /api/chat/sessions*`), all 12 typed SSE events, sanitization & reconnect tests | Medium | None (native FastAPI `StreamingResponse`) |
| **5D** | `frontend/` React + TS + Vite + Tailwind SPA: auth/eval-token login, streaming chat, restaurant/dish cards, tool trace drawer, live cart, dual-step approval modal, order tracker | Medium–High | `react`, `react-dom`, `vite`, `tailwindcss`, `typescript`, `lucide-react` |
| **5E** | Integrated Genie + UI + `/mcp` E2E checks (mocked CI + optional real Gemini smoke), Vercel Services `vercel.json` prep | Medium | None |
| **6** | `evals/` harness (all 40 supplied intents + 8 adversarial suites), live deploy & external MCP Inspector transcript, `README.md` 5-metric table, final submission | High | None |
| **7** | Priority bonus (Hinglish first) & polish | Low (Hinglish) | None |

### Remaining Technical Blockers / Prerequisites
1. **`GEMINI_API_KEY` & exact `GEMINI_MODEL` pricing:** Required locally in `.env` (never committed) before live Phase 5E/6 runs (mock provider unblocks Phases 5A–5D completely!).
2. **`AGENT_APPROVAL_KEY` (backend-only secret):** Required in `.env` / Vercel env to encrypt pending confirmation/high-value tokens at rest in `chat_sessions`.
3. **Production Neon `0002_checkout_context` migration & Vercel project setup:** Still pending owner authorization (dev Neon already at `0002_checkout_context`).
4. **Node/npm frontend toolchain:** Local `node v24.16.0` is available; `frontend/` will be scaffolded cleanly in Phase 5D.
5. **Competition deadline & 5-day commit conflict (ADR-014):** Target **26 Dec 2026 11:59 PM IST**; clarify with organizer (never backdate commits).
