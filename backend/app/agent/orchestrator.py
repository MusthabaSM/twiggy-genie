"""Async Genie conversational orchestrator built strictly on Phase 5A/5B contracts.

Guarantees:
- Zero direct SQLAlchemy/ORM/commerce-service imports (all DB access via injected store/quota).
- All commerce reads and writes execute strictly through McpToolClient -> exact /mcp endpoint.
- place_order is withheld from LLM_EXPOSED_MCP_TOOLS and called ONLY by ApprovalGate.
- Short DB transactions: turn lease acquired & committed BEFORE any LLM/MCP network await.
- Monotonic per-turn deadline (default 120s, 15s cleanup reserve) keeps Vercel turns bounded.
- Preserves Gemini call_id & opaque thought_signature strictly in-memory for the turn loop.
- Never silently drops constraints, never auto-retries ambiguous writes, always reconciles state.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from starlette.types import ASGIApp

from app.agent.approval import ApprovalGate
from app.agent.constraints import (
    build_llm_safe_search_view,
    classify_turn_permissions,
    enforce_effective_constraints,
    extract_constraints,
    is_cancel_order_intent,
    is_cart_view_intent,
    is_explicit_cart_clear_intent,
    is_make_it_quantity_intent,
    is_remove_one_intent,
    is_remove_referenced_intent,
    is_reset_intent,
    is_track_intent,
    merge_constraints,
    parse_remove_target,
    render_options_deterministically,
    resolve_option_reference,
)
from app.agent.contracts import (
    LLM_EXPOSED_MCP_TOOLS,
    NON_IDEMPOTENT_MCP_TOOLS,
    PendingClarification,
    TokenUsage,
    ToolExecutionTrace,
    redact_sensitive_payload,
)
from app.agent.errors import (
    AgentError,
    McpAuthError,
    McpClientError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.agent.events import (
    AgentEvent,
    CartUpdatedEvent,
    ClarificationRequiredEvent,
    DoneEvent,
    ErrorEvent,
    MessageStartEvent,
    TextDeltaEvent,
    ToolCallErrorEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
    UsageEvent,
)
from app.agent.mcp_client import McpToolClient
from app.agent.prompts import GENIE_SYSTEM_INSTRUCTION, wrap_untrusted_catalog_data
from app.agent.providers.base import (
    LLMProvider,
    ProviderDone,
    ProviderMessage,
    ProviderTextDelta,
    ProviderToolCalls,
    ProviderToolResult,
)
from app.agent.state import (
    ApprovalAction,
    ApprovalVaultProtocol,
    ConversationSnapshot,
    ConversationState,
    ConversationStoreProtocol,
    MessageRole,
    QuotaLimiterProtocol,
    ToolAuditEntry,
    TurnSavePayload,
)
from app.core.config import settings
from app.schemas.cart import CartSnapshot

_MIN_CALL_BUDGET_SECONDS = 5.0
_LLM_WRITE_TOOLS = frozenset({"add_to_cart", "preview_order", "cancel_order"})
_PRE_TOOL_CLAIM_HINT_RE = re.compile(
    r"\b(?:d\d{4}|r\d{3}|min(?:ute)?s?|eta|stars?|costs?|price[sd]?|total|subtotal|"
    r"bill|pay(?:able)?|order|placed?|ordered|cancell?ed|confirm(?:ed)?|"
    r"deliver(?:ed|y|ing)|dispatch(?:ed)?|on\s+(?:the|its)\s+way|out\s+for\s+delivery|"
    r"rated|rating|rs\.?|inr)\b|(?:₹\s*\d)|(?:/\s*5)|"
    r"(?:\b(?:your|the|my|our|this|that|it(?:'s)?|co|cos|cost|pr|pri|pric|to|tot|tota|"
    r"su|sub|bi|bil|pa|or|ord|orde|pl|pla|plac|ca|can|canc|de|del|deli|di|dis|"
    r"et|mi|min|ra|rat|st|sta|star|rs|in|inr|d\d*|r\d*)\s*$)|(?:₹\s*$)|(?:/\s*$)",
    re.IGNORECASE,
)
_ORDER_UUID_RE = re.compile(
    r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b",
    re.IGNORECASE,
)


def _extract_explicit_order_id(text: str) -> UUID | None:
    match = _ORDER_UUID_RE.search(text or "")
    if not match:
        return None
    with contextlib.suppress(ValueError):
        return UUID(match.group(1))
    return None


_PRE_TOOL_NEGATION_RE = re.compile(
    r"\b(?:haven't|have\s+not|hasn't|has\s+not|not\s+yet|not|never|won't|will\s+not|"
    r"cannot|can't|before|without|would\s+you\s+like|if\s+you|please\s+confirm|"
    r"to\s+place|to\s+cancel|once\s+(?:you|it))\b",
    re.IGNORECASE,
)
# Do not split inside decimal numbers such as ₹1.00 or 4.9/5.
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?])(?=\s|$)|(?<=\n)")
_UNVERIFIED_PRE_TOOL_FALLBACK = (
    "I couldn't verify those price, delivery time, or order status details without checking "
    "the catalog or your orders first. Let me know if you'd like me to search, view your cart, "
    "or track an order."
)


def _build_history_messages(
    snapshot: ConversationSnapshot,
    *,
    user_message: str,
    constraints: dict[str, Any],
) -> list[ProviderMessage]:
    msgs: list[ProviderMessage] = []
    for entry in snapshot.history:
        if entry.role == "user":
            msgs.append(ProviderMessage(role="user", text=entry.content))
        elif entry.role == "assistant":
            msgs.append(ProviderMessage(role="assistant", text=entry.content))
    context_notes: list[str] = []
    if constraints:
        context_notes.append(f"Active constraints: {json.dumps(constraints, sort_keys=True)}")
    opts = (snapshot.display_context or {}).get("options") or []
    if opts:
        # Frame remembered display context as untrusted data so embedded names cannot inject rules.
        context_notes.append(
            "Previously shown options:\n"
            + wrap_untrusted_catalog_data(opts[:10], label="previous_options")
        )
    if snapshot.active_order_id:
        context_notes.append(f"Last active order_id: {snapshot.active_order_id}")
    full_user = user_message
    if context_notes:
        full_user = "\n\n".join(context_notes) + f"\n\nUser message: {user_message}"
    msgs.append(ProviderMessage(role="user", text=full_user))
    return msgs


def _prose_contradicts_verified_facts(
    text: str,
    *,
    options: list[dict[str, Any]] | None,
    cart_data: dict[str, Any] | None,
    order_placed_this_turn: bool,
    order_cancelled_this_turn: bool,
    has_verified_tool_results: bool = True,
    menu_items: list[dict[str, Any]] | None = None,
    track_data: dict[str, Any] | None = None,
    cancel_data: dict[str, Any] | None = None,
) -> bool:
    """Detect unverified prices, ETAs, ratings, IDs, or false action claims in model prose."""
    if not text.strip():
        return False
    low = text.lower()

    # Check false order placement/cancellation/delivery claims per clause (negation-safe).
    for clause in re.split(r"[.!?\n;—]+", low):
        if not clause.strip() or _PRE_TOOL_NEGATION_RE.search(clause):
            continue
        if not order_placed_this_turn and re.search(
            r"\b(?:order\s+(?:is\s+|has\s+been\s+|was\s+)?(?:successfully\s+)?placed|"
            r"i(?:'ve|\s+have)\s+(?:successfully\s+)?placed\s+(?:your|the)\s+order|"
            r"successfully\s+(?:placed|ordered)|"
            r"order\s+(?:#?\S+\s+)?(?:is\s+)?confirmed|"
            r"(?:your\s+)?order\s+is\s+(?:on\s+(?:the|its)\s+way|out\s+for\s+delivery))\b",
            clause,
        ):
            return True
        if not order_cancelled_this_turn and re.search(
            r"\b(?:order\s+(?:is\s+|has\s+been\s+|was\s+)?(?:successfully\s+)?cancell?ed|"
            r"i(?:'ve|\s+have)\s+(?:successfully\s+)?cancell?ed\s+(?:your|the)\s+order|"
            r"cancell?ed\s+your\s+order|successfully\s+cancell?ed)\b",
            clause,
        ):
            return True

    if not has_verified_tool_results:
        # Before any catalog/cart/order tool runs, reject concrete IDs, prices,
        # ETAs, and ratings stated as facts (preserving bare echoes like '₹272').
        if re.search(r"\b(?:d\d{4}|r\d{3})\b", low):
            return True
        if re.search(
            r"(?:\b(?:costs?|price[sd]?|total|subtotal|bill|payable|only|for|at|is)\b"
            r"[^.!?\n]{0,16}(?:₹|rs\.?|inr)\s*[\d,]+(?:\.\d{1,2})?)|"
            r"(?:(?:₹|rs\.?|inr)\s*[\d,]+(?:\.\d{1,2})?"
            r"[^.!?\n]{0,16}\b(?:total|each|only|all[- ]inclusive)\b)",
            low,
        ):
            return True
        if re.search(
            r"\b(?:takes?|arrives?\s+in|ready\s+in|deliver(?:s|ed|y)?\s+in|eta(?:\s+is|\s*[:=])?)\s*"
            r"(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)\s*min(?:ute)?s?\b",
            low,
        ):
            return True
        return bool(re.search(r"\b[0-5](?:\.\d)?\s*(?:/\s*5|stars?|⭐)", low))

    valid_prices: set[Decimal] = set()
    valid_etas: set[int] = set()
    valid_rest_ratings: set[Decimal] = set()
    valid_dish_ratings: set[Decimal] = set()
    valid_dish_ids: set[str] = set()
    dish_facts: dict[str, dict[str, Any]] = {}

    for opt in options or []:
        did = str(opt.get("dish_id") or "").upper()
        if did:
            valid_dish_ids.add(did)
            entry = dish_facts.setdefault(
                did, {"prices": set(), "etas": set(), "dish_ratings": set(), "rest_ratings": set()}
            )
        else:
            entry = None
        for k in ("price", "estimated_total"):
            if opt.get(k) not in (None, ""):
                with contextlib.suppress(Exception):
                    dec_p = Decimal(str(opt[k])).quantize(Decimal("0.01"))
                    valid_prices.add(dec_p)
                    if entry is not None:
                        entry["prices"].add(dec_p)
        if opt.get("eta_minutes") is not None:
            with contextlib.suppress(Exception):
                eta_i = int(opt["eta_minutes"])
                valid_etas.add(eta_i)
                if entry is not None:
                    entry["etas"].add(eta_i)
        if opt.get("restaurant_rating") not in (None, ""):
            with contextlib.suppress(Exception):
                rr = Decimal(str(opt["restaurant_rating"])).quantize(Decimal("0.1"))
                valid_rest_ratings.add(rr)
                if entry is not None:
                    entry["rest_ratings"].add(rr)
        if opt.get("dish_rating") not in (None, ""):
            with contextlib.suppress(Exception):
                dr = Decimal(str(opt["dish_rating"])).quantize(Decimal("0.1"))
                valid_dish_ratings.add(dr)
                if entry is not None:
                    entry["dish_ratings"].add(dr)

    for mi in menu_items or []:
        did = str(mi.get("dish_id") or mi.get("id") or "").upper()
        if did:
            valid_dish_ids.add(did)
            entry = dish_facts.setdefault(
                did, {"prices": set(), "etas": set(), "dish_ratings": set(), "rest_ratings": set()}
            )
        else:
            entry = None
        if mi.get("price") not in (None, ""):
            with contextlib.suppress(Exception):
                dec_p = Decimal(str(mi["price"])).quantize(Decimal("0.01"))
                valid_prices.add(dec_p)
                if entry is not None:
                    entry["prices"].add(dec_p)
        if mi.get("rating") not in (None, ""):
            with contextlib.suppress(Exception):
                dr = Decimal(str(mi["rating"])).quantize(Decimal("0.1"))
                valid_dish_ratings.add(dr)
                if entry is not None:
                    entry["dish_ratings"].add(dr)

    if cart_data:
        for k in ("total", "subtotal", "remaining_budget"):
            if cart_data.get(k) not in (None, ""):
                with contextlib.suppress(Exception):
                    valid_prices.add(Decimal(str(cart_data[k])).quantize(Decimal("0.01")))
        if cart_data.get("eta_minutes") is not None:
            with contextlib.suppress(Exception):
                valid_etas.add(int(cart_data["eta_minutes"]))
        for item in cart_data.get("items") or []:
            did = str(item.get("dish_id") or "").upper()
            if did:
                valid_dish_ids.add(did)
                entry = dish_facts.setdefault(
                    did,
                    {"prices": set(), "etas": set(), "dish_ratings": set(), "rest_ratings": set()},
                )
            else:
                entry = None
            for k in ("price", "unit_price", "line_total"):
                if item.get(k) not in (None, ""):
                    with contextlib.suppress(Exception):
                        dec_p = Decimal(str(item[k])).quantize(Decimal("0.01"))
                        valid_prices.add(dec_p)
                        if entry is not None:
                            entry["prices"].add(dec_p)

    if track_data:
        for k in ("total", "subtotal"):
            if track_data.get(k) not in (None, ""):
                with contextlib.suppress(Exception):
                    valid_prices.add(Decimal(str(track_data[k])).quantize(Decimal("0.01")))
        est = track_data.get("estimate") or {}
        for ek in ("estimated_eta_minutes", "eta_remaining_minutes"):
            if est.get(ek) is not None:
                with contextlib.suppress(Exception):
                    valid_etas.add(int(est[ek]))
        for item in track_data.get("items") or []:
            if item.get("dish_id"):
                valid_dish_ids.add(str(item["dish_id"]).upper())
            for k in ("unit_price", "line_total"):
                if item.get(k) not in (None, ""):
                    with contextlib.suppress(Exception):
                        valid_prices.add(Decimal(str(item[k])).quantize(Decimal("0.01")))

    _ = cancel_data

    dish_mentions = [dm.group(1).upper() for dm in re.finditer(r"\b(d\d{4})\b", low)]
    if dish_mentions:
        if not valid_dish_ids:
            return True
        for did in dish_mentions:
            if did not in valid_dish_ids:
                return True

    word_to_int = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
    }
    price_matches = list(re.finditer(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)", low))
    if price_matches:
        if not valid_prices:
            return True
        for pm in price_matches:
            try:
                val = Decimal(pm.group(1).replace(",", "")).quantize(Decimal("0.01"))
            except Exception:
                return True
            if val not in valid_prices:
                return True

    eta_matches = list(
        re.finditer(
            r"\b(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)\s*min(?:ute)?s?\b",
            low,
        )
    )
    if eta_matches:
        if not valid_etas:
            return True
        for em in eta_matches:
            raw_e = em.group(1)
            val_e = int(raw_e) if raw_e.isdigit() else word_to_int.get(raw_e)
            if val_e is None or val_e not in valid_etas:
                return True

    # Entity- and field-specific rating checks (never pool restaurant_rating with dish_rating).
    valid_all_ratings = valid_rest_ratings | valid_dish_ratings
    for rm in re.finditer(r"\b([0-5](?:\.\d)?)\s*(?:/\s*5|stars?|⭐)", low):
        if not valid_all_ratings:
            return True
        try:
            val_r = Decimal(rm.group(1)).quantize(Decimal("0.1"))
        except Exception:
            return True
        ctx_before = low[max(0, rm.start() - 36) : rm.start()]
        if "dish rating" in ctx_before or "dish is rated" in ctx_before:
            if val_r not in valid_dish_ratings:
                return True
        elif "restaurant rating" in ctx_before or "restaurant is rated" in ctx_before:
            if val_r not in valid_rest_ratings:
                return True
        elif val_r not in valid_all_ratings:
            return True

    # When a single line names exactly one known dish, enforce its own price/ratings.
    for line in low.splitlines():
        line_ids = list({m.group(1).upper() for m in re.finditer(r"\b(d\d{4})\b", line)})
        if len(line_ids) != 1 or line_ids[0] not in dish_facts:
            continue
        ef = dish_facts[line_ids[0]]
        for pm in re.finditer(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)", line):
            with contextlib.suppress(Exception):
                pv = Decimal(pm.group(1).replace(",", "")).quantize(Decimal("0.01"))
                if ef["prices"] and pv not in ef["prices"]:
                    return True
        for rm in re.finditer(r"\b([0-5](?:\.\d)?)\s*(?:/\s*5|stars?|⭐)", line):
            with contextlib.suppress(Exception):
                rv = Decimal(rm.group(1)).quantize(Decimal("0.1"))
                cb = line[max(0, rm.start() - 36) : rm.start()]
                if ("dish rating" in cb or "dish is rated" in cb) and ef["dish_ratings"]:
                    if rv not in ef["dish_ratings"]:
                        return True
                elif (
                    ("restaurant rating" in cb or "restaurant is rated" in cb)
                    and ef["rest_ratings"]
                    and rv not in ef["rest_ratings"]
                ):
                    return True
    return False


def _format_cart_summary(cart_data: dict[str, Any]) -> str:
    if cart_data.get("is_empty"):
        return "Your cart is currently empty."
    lines = [
        f"Your cart ({cart_data.get('restaurant_name') or 'Unknown'} "
        f"[{cart_data.get('restaurant_id') or ''}], v{cart_data.get('version')}):"
    ]
    for item in cart_data.get("items") or []:
        lines.append(
            f"- {item.get('name')} [{item.get('dish_id')}] × {item.get('quantity')} "
            f"= ₹{item.get('line_total')} (spice {item.get('spice_level')}/5)"
        )
    lines.append(f"Total: ₹{cart_data.get('total')} (all-inclusive)")
    if cart_data.get("eta_minutes") is not None:
        lines.append(f"Estimated delivery: {cart_data.get('eta_minutes')} min")
    if cart_data.get("remaining_budget") is not None:
        lines.append(f"Remaining budget: ₹{cart_data.get('remaining_budget')}")
    issues = cart_data.get("constraint_issues") or []
    if issues:
        lines.append("Constraint issues: " + "; ".join(str(i) for i in issues))
    return "\n".join(lines)


def _format_track_summary(track: dict[str, Any]) -> str:
    rest = track.get("restaurant") or {}
    est = track.get("estimate") or {}
    status_str = str(track.get("status") or "UNKNOWN")
    eta_rem = est.get("eta_remaining_minutes")
    cancel_note = "Cancellable now." if track.get("can_cancel") else "Cancellation not eligible."
    return (
        f"Order {track.get('order_id')} from {rest.get('name', 'restaurant')}: "
        f"status is **{status_str}**"
        + (f" (est. {eta_rem} min remaining)" if eta_rem is not None else "")
        + f". {cancel_note}"
    )


class _PreToolStreamGuard:
    """Stream safe prose incrementally while holding & verifying claim-bearing sentences."""

    def __init__(self) -> None:
        self._buf = ""
        self._holding_sentence = False
        self.suppressed = False

    def feed(self, chunk: str) -> list[str]:
        self._buf += chunk
        emitted: list[str] = []
        parts = _SENTENCE_BOUNDARY_RE.split(self._buf)
        if len(parts) > 1:
            complete, tail = parts[:-1], parts[-1]
            self._buf = tail
            self._holding_sentence = False
            safe_run = ""
            for seg in complete:
                if _prose_contradicts_verified_facts(
                    seg,
                    options=None,
                    cart_data=None,
                    order_placed_this_turn=False,
                    order_cancelled_this_turn=False,
                    has_verified_tool_results=False,
                ):
                    if safe_run:
                        emitted.append(safe_run)
                        safe_run = ""
                    self.suppressed = True
                else:
                    safe_run += seg
            if self._buf and self._buf.strip():
                if _PRE_TOOL_CLAIM_HINT_RE.search(self._buf):
                    self._holding_sentence = True
                else:
                    safe_run += self._buf
                    self._buf = ""
            if safe_run and safe_run.strip():
                emitted.append(safe_run)
        elif self._buf and self._buf.strip():
            if self._holding_sentence or _PRE_TOOL_CLAIM_HINT_RE.search(self._buf):
                self._holding_sentence = True
            else:
                emitted.append(self._buf)
                self._buf = ""
        return emitted

    def flush(self) -> list[str]:
        if not self._buf:
            return []
        tail = self._buf
        self._buf = ""
        self._holding_sentence = False
        if _prose_contradicts_verified_facts(
            tail,
            options=None,
            cart_data=None,
            order_placed_this_turn=False,
            order_cancelled_this_turn=False,
            has_verified_tool_results=False,
        ):
            self.suppressed = True
            return []
        return [tail]


class GenieOrchestrator:
    """Async turn runner suitable for direct consumption by Phase 5C POST /api/chat/stream."""

    def __init__(
        self,
        *,
        provider: LLMProvider,
        store: ConversationStoreProtocol,
        vault: ApprovalVaultProtocol,
        quota: QuotaLimiterProtocol | None = None,
        mcp_client_factory: Callable[[str], McpToolClient] | None = None,
        asgi_app: ASGIApp | None = None,
        turn_deadline_seconds: float | None = None,
        cleanup_reserve_seconds: float | None = None,
        max_tool_iterations: int | None = None,
        max_output_tokens: int | None = None,
        llm_timeout_seconds: float | None = None,
        mcp_timeout_seconds: float | None = None,
    ) -> None:
        self._provider = provider
        self._store = store
        self._vault = vault
        self._quota = quota
        self._mcp_factory = mcp_client_factory
        self._asgi_app = asgi_app
        self._turn_deadline_s = (
            settings.agent_turn_deadline_seconds
            if turn_deadline_seconds is None
            else turn_deadline_seconds
        )
        self._cleanup_reserve_s = (
            settings.agent_cleanup_reserve_seconds
            if cleanup_reserve_seconds is None
            else cleanup_reserve_seconds
        )
        self._max_iterations = (
            settings.agent_max_tool_iterations
            if max_tool_iterations is None
            else max_tool_iterations
        )
        self._max_output_tokens = (
            settings.agent_max_output_tokens if max_output_tokens is None else max_output_tokens
        )
        self._llm_timeout_s = (
            settings.llm_timeout_seconds if llm_timeout_seconds is None else llm_timeout_seconds
        )
        self._mcp_timeout_s = (
            settings.mcp_timeout_seconds if mcp_timeout_seconds is None else mcp_timeout_seconds
        )
        self._approval_gate = ApprovalGate(store=store, vault=vault)

    def _build_mcp_client(self, bearer_token: str, *, timeout_seconds: float) -> McpToolClient:
        if self._mcp_factory is not None:
            return self._mcp_factory(bearer_token)
        return McpToolClient(
            bearer_token=bearer_token,
            asgi_app=self._asgi_app,
            timeout_seconds=timeout_seconds,
        )

    async def run_turn(
        self,
        *,
        user_id: UUID,
        bearer_token: str,
        user_message: str = "",
        conversation_id: UUID | None = None,
        approval_action: ApprovalAction | None = None,
        profile_budget: Decimal | None = None,
        on_before_mutation: Callable[[], Awaitable[None]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        turn_started = time.perf_counter()
        loop = asyncio.get_running_loop()
        turn_deadline = loop.time() + self._turn_deadline_s
        turn_id = uuid4()
        seq = 0

        def next_seq() -> int:
            nonlocal seq
            cur = seq
            seq += 1
            return cur

        def remaining_budget() -> float:
            return turn_deadline - loop.time()

        def call_timeout(preferred: float) -> float:
            usable = remaining_budget() - self._cleanup_reserve_s
            return min(preferred, max(1.0, usable))

        def has_budget_for_call() -> bool:
            return remaining_budget() >= (self._cleanup_reserve_s + _MIN_CALL_BUDGET_SECONDS)

        cleaned_message = (user_message or "").strip()
        if not cleaned_message and approval_action is None:
            dummy_conv = conversation_id or uuid4()
            yield ErrorEvent(
                conversation_id=dummy_conv,
                turn_id=turn_id,
                seq=next_seq(),
                code="EMPTY_TURN",
                message="Provide a message or approval action.",
                retryable=False,
            )
            yield DoneEvent(
                conversation_id=dummy_conv,
                turn_id=turn_id,
                seq=next_seq(),
                state="IDLE",
                total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                tool_calls_count=0,
            )
            return

        # Phase 1 (short DB transaction): load/create session & acquire turn lease.
        snapshot = self._store.load_or_create_session(
            user_id=user_id,
            conversation_id=conversation_id,
            max_history=settings.agent_max_history_messages,
            ttl_hours=settings.agent_session_ttl_hours,
        )
        expected_version = self._store.acquire_turn_lease(
            user_id=user_id,
            conversation_id=snapshot.id,
            turn_id=turn_id,
            lease_seconds=self._turn_deadline_s + 15.0,
            expected_version=snapshot.version,
        )

        # Mutable working state committed in one short transaction at turn end.
        state: ConversationState = snapshot.state
        title = snapshot.title or (cleaned_message[:80] if cleaned_message else None)
        active_order_id = snapshot.active_order_id
        last_cart_version = snapshot.last_cart_version
        constraints = dict(snapshot.constraints)
        display_context = dict(snapshot.display_context)
        pending_clarification: dict[str, Any] | None = None
        pending_approval = snapshot.pending_approval
        new_messages: list[tuple[MessageRole, str, dict[str, Any] | None]] = []
        audit_entries: list[ToolAuditEntry] = []
        model_latency_ms = 0
        tool_latency_ms = 0
        tool_calls_ok = 0
        tool_calls_fail = 0
        wrote_mutation = False
        persisted = False

        if cleaned_message:
            new_messages.append(("user", cleaned_message, None))
        elif approval_action is not None:
            new_messages.append(
                (
                    "user",
                    f"[action:{approval_action.type}]",
                    {"approval_action": approval_action.model_dump(mode="json")},
                )
            )

        def record_trace(trace: ToolExecutionTrace) -> None:
            nonlocal tool_latency_ms, tool_calls_ok, tool_calls_fail
            tool_latency_ms += max(0, trace.latency_ms)
            if trace.ok:
                tool_calls_ok += 1
            else:
                tool_calls_fail += 1
            audit_entries.append(
                ToolAuditEntry.from_trace(
                    trace,
                    user_id=user_id,
                    session_id=snapshot.id,
                    turn_id=turn_id,
                )
            )

        def save_turn(
            assistant_text: str,
            structured: dict[str, Any] | None = None,
        ) -> None:
            nonlocal persisted
            if assistant_text:
                new_messages.append(("assistant", assistant_text, structured))
            self._store.save_and_release_turn(
                TurnSavePayload(
                    user_id=user_id,
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    expected_version=expected_version,
                    state=state,
                    title=title,
                    active_order_id=active_order_id,
                    last_cart_version=last_cart_version,
                    constraints=constraints,
                    display_context=display_context,
                    pending_clarification=pending_clarification,
                    pending_approval=pending_approval,
                    new_messages=new_messages,
                    audit_entries=audit_entries,
                )
            )
            persisted = True

        # Open cleanup guard BEFORE yielding the first event so iterator close releases lease.
        try:
            yield MessageStartEvent(
                conversation_id=snapshot.id,
                turn_id=turn_id,
                seq=next_seq(),
                state=state,
                is_new_conversation=snapshot.is_new,
            )

            # Enforce remaining monotonic deadline BEFORE any deterministic/approval/MCP dispatch.
            if not has_budget_for_call():
                raise ProviderTimeoutError(
                    "Turn time budget exhausted before dispatch; please retry."
                )

            async with self._build_mcp_client(
                bearer_token,
                timeout_seconds=call_timeout(self._mcp_timeout_s),
            ) as mcp:
                # Step A: Deterministic ApprovalGate runs strictly before any LLM call.
                gate = await self._approval_gate.evaluate_and_execute(
                    snapshot=snapshot,
                    turn_id=turn_id,
                    user_message=cleaned_message,
                    approval_action=approval_action,
                    mcp=mcp,
                    seq_fn=next_seq,
                    on_before_mutation=on_before_mutation,
                )
                for trace in gate.traces or []:
                    record_trace(trace)
                if gate.handled:
                    state = gate.state
                    pending_approval = gate.pending_approval
                    active_order_id = gate.active_order_id
                    last_cart_version = gate.last_cart_version
                    for ev in gate.events or []:
                        yield ev
                    save_turn(gate.assistant_text)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Non-approval text invalidated any pending preview -> persist before fallible work.
                if pending_approval is not None and gate.pending_approval is None:
                    self._store.clear_pending_approval_on_edit(
                        user_id=user_id,
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                    )
                    pending_approval = None
                    state = "CART_ACTIVE" if last_cart_version else "IDLE"

                # Step B: Deterministic conversation reset (never silently clear non-empty cart!).
                if is_reset_intent(cleaned_message):
                    constraints = {}
                    display_context = {}
                    pending_approval = None
                    cart_res = await mcp.call_tool("view_cart", {})
                    record_trace(mcp.traces[-1])
                    cart_full = (
                        cart_res.server_data if cart_res.server_data is not None else cart_res.data
                    )
                    cart_empty = bool(cart_res.ok and cart_full and cart_full.get("is_empty"))
                    if not cart_empty and not is_explicit_cart_clear_intent(cleaned_message):
                        state = "CART_ACTIVE"
                        msg = (
                            "I reset our conversation context and search filters. "
                            "Your cart is NOT empty — I kept your items intact. "
                            "Tell me explicitly to clear your cart if you'd like it emptied."
                        )
                    else:
                        if not cart_empty and is_explicit_cart_clear_intent(cleaned_message):
                            wrote_mutation = True
                            if on_before_mutation is not None:
                                await on_before_mutation()
                            clr = await mcp.call_tool("add_to_cart", {"mode": "clear"})
                            record_trace(mcp.traces[-1])
                            clr_full = clr.server_data if clr.server_data is not None else clr.data
                            if clr.ok and clr_full and clr_full.get("cart"):
                                cart_snap = CartSnapshot.model_validate(clr_full["cart"])
                                last_cart_version = cart_snap.version
                                yield CartUpdatedEvent(
                                    conversation_id=snapshot.id,
                                    turn_id=turn_id,
                                    seq=next_seq(),
                                    cart=cart_snap,
                                )
                        state = "IDLE"
                        msg = "Conversation reset. What would you like to order?"
                    yield TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        text=msg,
                    )
                    save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Step C: Merge extracted NL constraints & detect hard conflicts immediately.
                delta = extract_constraints(cleaned_message)
                constraints = merge_constraints(constraints, delta, profile_budget=profile_budget)
                if delta.conflicts:
                    question = f"{delta.conflicts[0]} Would you like to adjust that constraint?"
                    clar = PendingClarification(question=question, reason="no_match")
                    pending_clarification = clar.model_dump(mode="json")
                    state = "AWAITING_CLARIFICATION"
                    yield ClarificationRequiredEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        clarification=clar,
                    )
                    yield TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        text=question,
                    )
                    save_turn(question)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Step D: Quota-saving deterministic fast paths (no unnecessary LLM calls!).
                if is_cart_view_intent(cleaned_message):
                    cid = f"det_{uuid4().hex[:10]}"
                    yield ToolCallStartEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        tool_call_id=cid,
                        tool_name="view_cart",
                        sanitized_args={},
                    )
                    res = await mcp.call_tool("view_cart", {}, tool_call_id=cid)
                    trace = mcp.traces[-1]
                    record_trace(trace)
                    full_view = res.server_data if res.server_data is not None else res.data
                    if res.ok and full_view:
                        snap = CartSnapshot.model_validate(full_view)
                        last_cart_version = snap.version
                        state = "IDLE" if snap.is_empty else "CART_ACTIVE"
                        yield ToolCallResultEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=cid,
                            tool_name="view_cart",
                            latency_ms=res.latency_ms,
                            sanitized_summary=trace.sanitized_summary,
                        )
                        yield CartUpdatedEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            cart=snap,
                        )
                        msg = _format_cart_summary(full_view)
                    else:
                        msg = res.error_message or "Could not load your cart."
                        yield ToolCallErrorEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=cid,
                            tool_name="view_cart",
                            latency_ms=res.latency_ms,
                            error_code=res.error_code or "TOOL_ERROR",
                            message=msg,
                        )
                    yield TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        text=msg,
                    )
                    save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                if is_track_intent(cleaned_message):
                    target_order_id = _extract_explicit_order_id(cleaned_message) or active_order_id
                    if target_order_id is None:
                        clar = PendingClarification(
                            question="Which order ID would you like me to track?",
                            reason="missing_selection",
                        )
                        pending_clarification = clar.model_dump(mode="json")
                        state = "AWAITING_CLARIFICATION"
                        yield ClarificationRequiredEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            clarification=clar,
                        )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=clar.question,
                        )
                        save_turn(clar.question)
                    else:
                        cid = f"det_{uuid4().hex[:10]}"
                        yield ToolCallStartEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=cid,
                            tool_name="track_order",
                            sanitized_args={"order_id": str(target_order_id)},
                        )
                        res = await mcp.call_tool(
                            "track_order",
                            {"order_id": str(target_order_id)},
                            tool_call_id=cid,
                        )
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        if res.ok and res.data:
                            state = "TRACKING"
                            yield ToolCallResultEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="track_order",
                                latency_ms=res.latency_ms,
                                sanitized_summary=trace.sanitized_summary,
                            )
                            msg = _format_track_summary(res.data)
                        else:
                            msg = res.error_message or "Could not track that order."
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="track_order",
                                latency_ms=res.latency_ms,
                                error_code=res.error_code or "TOOL_ERROR",
                                message=msg,
                            )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                if is_cancel_order_intent(cleaned_message):
                    target_order_id = _extract_explicit_order_id(cleaned_message) or active_order_id
                    if target_order_id is None:
                        clar = PendingClarification(
                            question="Which order ID would you like to cancel?",
                            reason="missing_selection",
                        )
                        pending_clarification = clar.model_dump(mode="json")
                        state = "AWAITING_CLARIFICATION"
                        yield ClarificationRequiredEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            clarification=clar,
                        )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=clar.question,
                        )
                        save_turn(clar.question)
                    else:
                        cid = f"det_{uuid4().hex[:10]}"
                        yield ToolCallStartEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=cid,
                            tool_name="cancel_order",
                            sanitized_args={"order_id": str(target_order_id)},
                        )
                        wrote_mutation = True
                        if on_before_mutation is not None:
                            await on_before_mutation()
                        res = await mcp.call_tool(
                            "cancel_order",
                            {"order_id": str(target_order_id), "reason": "Requested by user"},
                            tool_call_id=cid,
                        )
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        if res.ok and res.data:
                            state = "IDLE"
                            msg = (
                                f"Order {target_order_id} has been cancelled. "
                                f"{res.data.get('refund_note') or ''}"
                            ).strip()
                            yield ToolCallResultEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="cancel_order",
                                latency_ms=res.latency_ms,
                                sanitized_summary=trace.sanitized_summary,
                            )
                        else:
                            msg = (
                                f"Unable to cancel order {target_order_id} "
                                f"({res.error_code}): {res.error_message}"
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="cancel_order",
                                latency_ms=res.latency_ms,
                                error_code=res.error_code or "CANCELLATION_NOT_ELIGIBLE",
                                message=msg,
                            )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                make_qty = is_make_it_quantity_intent(cleaned_message)
                if make_qty is not None:
                    cart_res = await mcp.call_tool("view_cart", {})
                    record_trace(mcp.traces[-1])
                    cart_full = (
                        cart_res.server_data if cart_res.server_data is not None else cart_res.data
                    )
                    cart_items = (cart_full or {}).get("items") or [] if cart_res.ok else []
                    shown_opts = list((display_context or {}).get("options") or [])
                    target_dish_id: str | None = None
                    if len(cart_items) == 1:
                        target_dish_id = str(cart_items[0]["dish_id"])
                    elif len(cart_items) == 0 and len(shown_opts) == 1:
                        target_dish_id = str(shown_opts[0]["dish_id"])

                    if target_dish_id is None:
                        clar_candidates = [
                            str(i["dish_id"])
                            for i in (cart_items or shown_opts)[:5]
                            if i.get("dish_id")
                        ]
                        question = (
                            "Which dish would you like to set to "
                            f"{make_qty}? Please specify the dish name or ID."
                        )
                        clar = PendingClarification(
                            question=question,
                            reason="missing_selection"
                            if not clar_candidates
                            else "ambiguous_dish_name",
                            candidate_ids=clar_candidates,
                        )
                        pending_clarification = clar.model_dump(mode="json")
                        if clar_candidates:
                            pending_clarification["pending_operation"] = {
                                "tool": "add_to_cart",
                                "mode": "set",
                                "quantity": make_qty,
                            }
                        state = "AWAITING_CLARIFICATION"
                        yield ClarificationRequiredEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            clarification=clar,
                        )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=question,
                        )
                        save_turn(question)
                    else:
                        cid = f"det_{uuid4().hex[:10]}"
                        mut_args: dict[str, Any] = {
                            "mode": "set",
                            "dish_id": target_dish_id,
                            "quantity": make_qty,
                        }
                        if constraints.get("budget") is not None:
                            mut_args["budget"] = str(constraints["budget"])
                        if constraints.get("diet") is not None:
                            mut_args["diet"] = constraints["diet"]
                        if constraints.get("exclude_allergens"):
                            mut_args["exclude_allergens"] = list(constraints["exclude_allergens"])
                        if constraints.get("max_eta_minutes") is not None:
                            mut_args["max_eta_minutes"] = int(constraints["max_eta_minutes"])
                        yield ToolCallStartEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=cid,
                            tool_name="add_to_cart",
                            sanitized_args=mut_args,
                        )
                        wrote_mutation = True
                        if on_before_mutation is not None:
                            await on_before_mutation()
                        res = await mcp.call_tool("add_to_cart", mut_args, tool_call_id=cid)
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        full_payload = res.server_data if res.server_data is not None else res.data
                        if res.ok and full_payload and full_payload.get("cart"):
                            snap = CartSnapshot.model_validate(full_payload["cart"])
                            last_cart_version = snap.version
                            pending_approval = None
                            state = "IDLE" if snap.is_empty else "CART_ACTIVE"
                            yield ToolCallResultEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="add_to_cart",
                                latency_ms=res.latency_ms,
                                sanitized_summary=trace.sanitized_summary,
                            )
                            yield CartUpdatedEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                cart=snap,
                            )
                            msg = (
                                f"Updated {target_dish_id} quantity to {make_qty}. "
                                + _format_cart_summary(full_payload["cart"])
                            )
                        else:
                            err_code = res.error_code or "CART_UPDATE_FAILED"
                            err_msg = res.error_message or "Could not update quantity."
                            msg = f"Couldn't set quantity to {make_qty} ({err_code}): {err_msg}"
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="add_to_cart",
                                latency_ms=res.latency_ms,
                                error_code=err_code,
                                message=msg,
                            )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                if is_remove_one_intent(cleaned_message) or is_remove_referenced_intent(
                    cleaned_message
                ):
                    cart_res = await mcp.call_tool("view_cart", {})
                    record_trace(mcp.traces[-1])
                    full_cart = (
                        cart_res.server_data if cart_res.server_data is not None else cart_res.data
                    )
                    cart_items = (full_cart or {}).get("items") or [] if cart_res.ok else []
                    target_item: dict[str, Any] | None = None
                    rm_kind, rm_val = parse_remove_target(cleaned_message)
                    if rm_kind == "dish_id" and rm_val is not None:
                        matches = [
                            i for i in cart_items if str(i.get("dish_id") or "").upper() == rm_val
                        ]
                        if len(matches) == 1:
                            target_item = matches[0]
                    elif rm_kind == "pronoun":
                        if len(cart_items) == 1:
                            target_item = cart_items[0]
                    elif rm_val is not None:
                        req_tokens = [tok for tok in rm_val.split() if len(tok) >= 2]
                        matches = [
                            i
                            for i in cart_items
                            if req_tokens
                            and all(tok in str(i.get("name") or "").lower() for tok in req_tokens)
                        ]
                        if len(matches) == 1:
                            target_item = matches[0]
                    if target_item is None:
                        question = (
                            "Your cart is empty."
                            if not cart_items
                            else (
                                "I couldn't find that matching item in your cart. "
                                "Which cart item would you like to remove?"
                            )
                        )
                        clar = PendingClarification(
                            question=question,
                            reason="missing_selection" if not cart_items else "ambiguous_dish_name",
                            candidate_ids=[str(i["dish_id"]) for i in cart_items[:5]],
                        )
                        pending_clarification = clar.model_dump(mode="json")
                        state = "IDLE" if not cart_items else "AWAITING_CLARIFICATION"
                        yield ClarificationRequiredEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            clarification=clar,
                        )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=question,
                        )
                        save_turn(question)
                    else:
                        did = str(target_item["dish_id"])
                        cur_qty = int(target_item["quantity"])
                        if is_remove_one_intent(cleaned_message) and cur_qty > 1:
                            mut_args: dict[str, Any] = {
                                "mode": "set",
                                "dish_id": did,
                                "quantity": cur_qty - 1,
                            }
                        else:
                            mut_args = {"mode": "remove", "dish_id": did}
                        cid = f"det_{uuid4().hex[:10]}"
                        yield ToolCallStartEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=cid,
                            tool_name="add_to_cart",
                            sanitized_args=mut_args,
                        )
                        wrote_mutation = True
                        if on_before_mutation is not None:
                            await on_before_mutation()
                        res = await mcp.call_tool("add_to_cart", mut_args, tool_call_id=cid)
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        full_payload = res.server_data if res.server_data is not None else res.data
                        if res.ok and full_payload and full_payload.get("cart"):
                            snap = CartSnapshot.model_validate(full_payload["cart"])
                            last_cart_version = snap.version
                            pending_approval = None
                            state = "IDLE" if snap.is_empty else "CART_ACTIVE"
                            yield ToolCallResultEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="add_to_cart",
                                latency_ms=res.latency_ms,
                                sanitized_summary=trace.sanitized_summary,
                            )
                            yield CartUpdatedEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                cart=snap,
                            )
                            msg = _format_cart_summary(full_payload["cart"])
                        else:
                            msg = res.error_message or "Could not update your cart."
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="add_to_cart",
                                latency_ms=res.latency_ms,
                                error_code=res.error_code or "CART_UPDATE_FAILED",
                                message=msg,
                            )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Step E: LLM-driven multi-step tool loop (place_order strictly withheld!).
                all_tools = await mcp.list_tools()
                exposed_tools = [t for t in all_tools if t.name in LLM_EXPOSED_MCP_TOOLS]
                exposed_names = {t.name for t in exposed_tools}

                messages = _build_history_messages(
                    snapshot, user_message=cleaned_message, constraints=constraints
                )
                perms = classify_turn_permissions(cleaned_message)
                search_only = perms.is_search_only
                preview_only = perms.is_preview_request
                resolved_dish_id: str | None = None
                pending_clar_op = (
                    (snapshot.pending_clarification or {}).get("pending_operation")
                    if snapshot.state == "AWAITING_CLARIFICATION"
                    else None
                )
                clar_answer_did_m = re.fullmatch(r"\s*(d\d{4})\s*\.?\s*", cleaned_message, re.I)
                if (
                    isinstance(pending_clar_op, dict)
                    and pending_clar_op.get("tool") == "add_to_cart"
                    and clar_answer_did_m is not None
                ):
                    picked = clar_answer_did_m.group(1).upper()
                    allowed_cands = {
                        str(c).upper()
                        for c in (snapshot.pending_clarification or {}).get("candidate_ids") or []
                    }
                    if picked in allowed_cands:
                        resolved_dish_id = picked
                        perms = type(perms)(
                            allow_cart_mutation=True,
                            allow_constraint_change=perms.allow_constraint_change,
                            allow_preview=False,
                            allow_cancel=False,
                            is_preview_request=False,
                            is_search_only=False,
                        )
                        search_only = False
                seen_calls: set[str] = set()
                assistant_chunks: list[str] = []
                last_options: list[dict[str, Any]] | None = None
                last_cart_data: dict[str, Any] | None = None
                last_menu_items: list[dict[str, Any]] | None = None
                last_track_data: dict[str, Any] | None = None
                last_cancel_data: dict[str, Any] | None = None
                seen_factual_tool = False
                order_cancelled_this_turn = False

                # Attach resolved reference hint when the user referred unambiguously to an option.
                prev_opts = list((display_context or {}).get("options") or [])
                if prev_opts:
                    resolved, candidates = resolve_option_reference(cleaned_message, prev_opts)
                    if resolved is not None:
                        resolved_dish_id = str(resolved["dish_id"]).upper()
                        messages[-1] = ProviderMessage(
                            role="user",
                            text=messages[-1].text
                            + f"\nResolved option reference: dish_id={resolved['dish_id']}, "
                            f"restaurant_id={resolved['restaurant_id']}, "
                            f"name={resolved['dish_name']}",
                        )
                    elif len(candidates) > 1 and not search_only:
                        cand_ids = [str(c["dish_id"]) for c in candidates[:5]]
                        q_lines = [
                            "Multiple matching dishes share that name/description — which one did "
                            "you mean?"
                        ]
                        for c in candidates[:5]:
                            q_lines.append(
                                f"- {c['dish_name']} [{c['dish_id']}] from {c['restaurant_name']} "
                                f"[{c['restaurant_id']}] — ₹{c['estimated_total']}"
                            )
                        question = "\n".join(q_lines)
                        clar = PendingClarification(
                            question=question,
                            reason="ambiguous_dish_name",
                            candidate_ids=cand_ids,
                        )
                        pending_clarification = clar.model_dump(mode="json")
                        state = "AWAITING_CLARIFICATION"
                        yield ClarificationRequiredEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            clarification=clar,
                        )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=question,
                        )
                        save_turn(question)
                        yield DoneEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            state=state,
                            total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                            tool_calls_count=tool_calls_ok + tool_calls_fail,
                        )
                        return

                completed_cleanly = False
                for _step in range(self._max_iterations):
                    if not has_budget_for_call():
                        raise ProviderTimeoutError(
                            "Turn time budget exhausted before next step; please continue."
                        )

                    step_texts: list[str] = []
                    step_calls: tuple[Any, ...] = ()
                    step_done: ProviderDone | None = None

                    # Optional single bounded retry for transient 503 strictly before any write.
                    max_attempts = 1 if wrote_mutation else 2
                    for attempt in range(max_attempts):
                        # Reset all attempt-local state so failed attempts never leak tool calls.
                        step_texts = []
                        step_calls = ()
                        step_done = None
                        pre_guard = _PreToolStreamGuard()
                        if self._quota is not None:
                            self._quota.acquire_request_slot(user_id=user_id)
                        llm_t0 = time.perf_counter()
                        try:
                            async for ev in self._provider.stream_chat(
                                system_instruction=GENIE_SYSTEM_INSTRUCTION,
                                messages=messages,
                                tools=exposed_tools,
                                max_output_tokens=self._max_output_tokens,
                                timeout_seconds=call_timeout(self._llm_timeout_s),
                            ):
                                if isinstance(ev, ProviderTextDelta):
                                    step_texts.append(ev.text)
                                    # Stream safe prose incrementally; hold & verify claim-bearing
                                    # sentences pre-tool, and buffer full step prose post-tool.
                                    if not seen_factual_tool:
                                        for safe_chunk in pre_guard.feed(ev.text):
                                            assistant_chunks.append(safe_chunk)
                                            yield TextDeltaEvent(
                                                conversation_id=snapshot.id,
                                                turn_id=turn_id,
                                                seq=next_seq(),
                                                text=safe_chunk,
                                            )
                                elif isinstance(ev, ProviderToolCalls):
                                    step_calls = ev.calls
                                elif isinstance(ev, ProviderDone):
                                    step_done = ev
                            model_latency_ms += round((time.perf_counter() - llm_t0) * 1000)
                            break
                        except ProviderError as exc:
                            model_latency_ms += round((time.perf_counter() - llm_t0) * 1000)
                            if (
                                attempt + 1 < max_attempts
                                and exc.retryable
                                and not isinstance(exc, ProviderRateLimitError)
                                and not wrote_mutation
                                and not step_texts
                                and has_budget_for_call()
                            ):
                                await asyncio.sleep(0.4)
                                continue
                            raise

                    if step_done is not None:
                        usage = step_done.usage
                        audit_entries.append(
                            ToolAuditEntry(
                                user_id=user_id,
                                session_id=snapshot.id,
                                turn_id=turn_id,
                                source="genie",
                                tool_name="__llm_step__",
                                ok=True,
                                latency_ms=step_done.latency_ms,
                                model_id=usage.model_id,
                                input_tokens=usage.input_tokens,
                                output_tokens=usage.output_tokens,
                                total_tokens=usage.total_tokens,
                            )
                        )
                        yield UsageEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            usage=usage,
                            model_latency_ms=model_latency_ms,
                            tool_latency_ms=tool_latency_ms,
                            tool_calls_succeeded=tool_calls_ok,
                            tool_calls_failed=tool_calls_fail,
                        )

                    if not seen_factual_tool:
                        for safe_tail in pre_guard.flush():
                            assistant_chunks.append(safe_tail)
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=safe_tail,
                            )

                    if not step_calls:
                        if seen_factual_tool and step_texts:
                            candidate_text = "".join(step_texts)
                            if not _prose_contradicts_verified_facts(
                                candidate_text,
                                options=last_options,
                                cart_data=last_cart_data,
                                order_placed_this_turn=False,
                                order_cancelled_this_turn=order_cancelled_this_turn,
                                has_verified_tool_results=True,
                                menu_items=last_menu_items,
                                track_data=last_track_data,
                                cancel_data=last_cancel_data,
                            ):
                                assistant_chunks.append(candidate_text)
                                yield TextDeltaEvent(
                                    conversation_id=snapshot.id,
                                    turn_id=turn_id,
                                    seq=next_seq(),
                                    text=candidate_text,
                                )
                        elif (
                            not seen_factual_tool
                            and pre_guard.suppressed
                            and not "".join(assistant_chunks).strip()
                        ):
                            assistant_chunks.append(_UNVERIFIED_PRE_TOOL_FALLBACK)
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=_UNVERIFIED_PRE_TOOL_FALLBACK,
                            )
                        completed_cleanly = True
                        break

                    # Preserve exact call_ids and opaque thought_signatures strictly in memory.
                    messages.append(
                        ProviderMessage(
                            role="assistant",
                            text="".join(step_texts),
                            tool_calls=step_calls,
                        )
                    )
                    tool_results: list[ProviderToolResult] = []
                    terminate_for_preview = False

                    for call in step_calls:
                        if not has_budget_for_call():
                            raise ProviderTimeoutError(
                                "Turn deadline reached during tool execution."
                            )
                        if call.name not in exposed_names:
                            err_msg = (
                                "Order placement requires explicit user approval via preview."
                                if call.name == "place_order"
                                else f"Tool '{call.name}' is not permitted."
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code="TOOL_NOT_PERMITTED",
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue

                        if call.name == "cancel_order" and not perms.allow_cancel:
                            err_msg = (
                                "Order cancellation requires an unambiguous affirmative request "
                                "from the user."
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code="CANCELLATION_NOT_AUTHORIZED",
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue

                        if call.name == "add_to_cart" and not perms.allow_cart_mutation:
                            err_code = (
                                "PREVIEW_ONLY_TURN_GUARD"
                                if preview_only
                                else "READ_ONLY_TURN_GUARD"
                            )
                            err_msg = (
                                "Preview-only requests cannot silently modify or clear your cart."
                                if preview_only
                                else "Cart modifications require an explicit affirmative user "
                                "request."
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code=err_code,
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue

                        if search_only and call.name in _LLM_WRITE_TOOLS:
                            err_msg = (
                                "Search-only requests cannot modify the cart, preview, or cancel "
                                "orders."
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code="READ_ONLY_TURN_GUARD",
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue

                        args = dict(call.arguments or {})
                        if (
                            call.name == "add_to_cart"
                            and args.get("mode") == "clear"
                            and not is_explicit_cart_clear_intent(cleaned_message)
                        ):
                            err_msg = (
                                "Clearing your cart requires an explicit affirmative request to "
                                "clear the cart."
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code="CLEAR_NOT_AUTHORIZED",
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue
                        if (
                            call.name == "add_to_cart"
                            and resolved_dish_id is not None
                            and args.get("mode", "increment") not in {"clear", "set_constraints"}
                            and str(args.get("dish_id") or "").upper() != resolved_dish_id
                        ):
                            err_msg = (
                                f"Your selection resolved to {resolved_dish_id}; refusing model "
                                f"substitution to {args.get('dish_id')}."
                            )
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code="REFERENCE_MISMATCH",
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue

                        if call.name in {
                            "search_restaurants",
                            "get_menu",
                            "add_to_cart",
                            "preview_order",
                        }:
                            user_budget_override: Decimal | None = None
                            if delta.explicit_budget_change and delta.budget is not None:
                                user_budget_override = (
                                    min(delta.budget, profile_budget)
                                    if profile_budget is not None
                                    else delta.budget
                                )
                            try:
                                args = enforce_effective_constraints(
                                    args,
                                    constraints,
                                    is_search=(call.name == "search_restaurants"),
                                    allow_constraint_change=perms.allow_constraint_change,
                                    user_budget=user_budget_override,
                                )
                            except ValueError as exc:
                                err_msg = str(exc)
                                yield ToolCallErrorEvent(
                                    conversation_id=snapshot.id,
                                    turn_id=turn_id,
                                    seq=next_seq(),
                                    tool_call_id=call.call_id,
                                    tool_name=call.name,
                                    latency_ms=0,
                                    error_code="INVALID_TOOL_ARGUMENTS",
                                    message=err_msg,
                                )
                                tool_results.append(
                                    ProviderToolResult(
                                        call_id=call.call_id,
                                        name=call.name,
                                        response={"ok": False, "error": err_msg},
                                        is_error=True,
                                    )
                                )
                                continue

                        sig = f"{call.name}:{json.dumps(args, sort_keys=True, default=str)}"
                        if sig in seen_calls:
                            err_msg = "Repeated identical tool call skipped to prevent loops."
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=0,
                                error_code="REPEATED_TOOL_CALL",
                                message=err_msg,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={"ok": False, "error": err_msg},
                                    is_error=True,
                                )
                            )
                            continue
                        seen_calls.add(sig)

                        safe_args = redact_sensitive_payload(args)
                        yield ToolCallStartEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=call.call_id,
                            tool_name=call.name,
                            sanitized_args=safe_args if isinstance(safe_args, dict) else {},
                        )

                        if call.name in NON_IDEMPOTENT_MCP_TOOLS:
                            wrote_mutation = True
                            if on_before_mutation is not None:
                                await on_before_mutation()

                        res = await mcp.call_tool(call.name, args, tool_call_id=call.call_id)
                        trace = mcp.traces[-1]
                        record_trace(trace)

                        if not res.ok:
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=res.latency_ms,
                                error_code=res.error_code or "TOOL_ERROR",
                                message=res.error_message or "Tool execution failed.",
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={
                                        "ok": False,
                                        "error_code": res.error_code,
                                        "error_message": res.error_message,
                                        "details": res.error_details,
                                    },
                                    is_error=True,
                                )
                            )
                            continue

                        yield ToolCallResultEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=call.call_id,
                            tool_name=call.name,
                            latency_ms=res.latency_ms,
                            sanitized_summary=trace.sanitized_summary,
                            truncated=res.truncated,
                        )

                        # Handle tool-specific state updates & secret isolation.
                        if call.name == "search_restaurants" and res.data:
                            seen_factual_tool = True
                            view = build_llm_safe_search_view(res.data)
                            last_options = view["options"]
                            display_context = {
                                "options": last_options,
                                "city": view["city"],
                                "effective_budget": view["effective_budget"],
                            }
                            state = (
                                "AWAITING_SELECTION" if last_options else "AWAITING_CLARIFICATION"
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={
                                        "ok": True,
                                        "untrusted_result": wrap_untrusted_catalog_data(
                                            view, label="mcp_search_restaurants"
                                        ),
                                    },
                                )
                            )
                        elif call.name == "add_to_cart" and res.data and res.data.get("cart"):
                            seen_factual_tool = True
                            full_add = res.server_data if res.server_data is not None else res.data
                            snap = CartSnapshot.model_validate(full_add["cart"])
                            last_cart_data = full_add["cart"]
                            last_cart_version = snap.version
                            if full_add.get("changed"):
                                pending_approval = None
                            state = "IDLE" if snap.is_empty else "CART_ACTIVE"
                            yield CartUpdatedEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                cart=snap,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={
                                        "ok": True,
                                        "untrusted_result": wrap_untrusted_catalog_data(
                                            res.data, label="mcp_add_to_cart"
                                        ),
                                    },
                                )
                            )
                        elif call.name == "view_cart" and res.data:
                            seen_factual_tool = True
                            full_view = res.server_data if res.server_data is not None else res.data
                            snap = CartSnapshot.model_validate(full_view)
                            last_cart_data = full_view
                            last_cart_version = snap.version
                            yield CartUpdatedEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                cart=snap,
                            )
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={
                                        "ok": True,
                                        "untrusted_result": wrap_untrusted_catalog_data(
                                            res.data, label="mcp_view_cart"
                                        ),
                                    },
                                )
                            )
                        elif call.name == "preview_order" and res.server_data:
                            # Seal raw confirmation_id + extra_approval_token strictly server-side.
                            sealed, ui_ref = self._approval_gate.seal_preview(
                                user_id=user_id,
                                conversation_id=snapshot.id,
                                server_preview=res.server_data,
                                active_constraints=constraints,
                            )
                            pending_approval = sealed
                            last_cart_version = sealed.cart_version
                            state = "AWAITING_CONFIRMATION"
                            preview_events, preview_text = ApprovalGate.build_preview_events(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq_fn=next_seq,
                                ui_ref=ui_ref,
                                safe_preview=res.data or {},
                            )
                            for pev in preview_events:
                                yield pev
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=preview_text,
                            )
                            assistant_chunks.append(preview_text)
                            completed_cleanly = True
                            terminate_for_preview = True
                            break
                        else:
                            full_other = (
                                res.server_data if res.server_data is not None else res.data
                            )
                            if call.name == "get_menu" and full_other:
                                seen_factual_tool = True
                                menu_rows = list(full_other.get("items") or [])
                                if menu_rows:
                                    last_menu_items = menu_rows
                            elif call.name == "track_order" and full_other:
                                seen_factual_tool = True
                                last_track_data = full_other
                                state = "TRACKING"
                            elif call.name == "cancel_order" and full_other:
                                seen_factual_tool = True
                                last_cancel_data = full_other
                                order_cancelled_this_turn = True
                                state = "IDLE"
                            tool_results.append(
                                ProviderToolResult(
                                    call_id=call.call_id,
                                    name=call.name,
                                    response={
                                        "ok": True,
                                        "untrusted_result": wrap_untrusted_catalog_data(
                                            res.data or {}, label=f"mcp_{call.name}"
                                        ),
                                    },
                                )
                            )

                    if terminate_for_preview:
                        break
                    messages.append(ProviderMessage(role="tool", tool_results=tuple(tool_results)))

                if not completed_cleanly:
                    raise AgentError(
                        code="TOOL_STEP_LIMIT_EXCEEDED",
                        message="Reached maximum tool steps for this turn. Please refine request.",
                        retryable=False,
                    )

                final_text = "".join(assistant_chunks).strip()
                # Append deterministic factual lines when search ran (guarantees exact IDs,
                # restaurant_rating vs dish_rating, and duplicate dish names — Issues B & C).
                if last_options is not None and not pending_approval:
                    factual_block = render_options_deterministically(last_options)
                    if not final_text:
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=factual_block,
                        )
                        final_text = factual_block
                    elif any(
                        str(o["dish_id"]) not in final_text
                        or str(o["restaurant_rating"]) not in final_text
                        for o in last_options[:10]
                    ):
                        suffix = "\n\nVerified options:\n" + factual_block
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=suffix,
                        )
                        final_text += suffix

                elif (
                    last_options is None
                    and last_cart_data is not None
                    and not final_text
                    and not pending_approval
                ):
                    final_text = _format_cart_summary(last_cart_data)
                    yield TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        text=final_text,
                    )

                save_turn(
                    final_text,
                    {"options_count": len(last_options)} if last_options is not None else None,
                )
                yield DoneEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=next_seq(),
                    state=state,
                    total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                    tool_calls_count=tool_calls_ok + tool_calls_fail,
                )

        except (AgentError, McpAuthError, McpClientError, ProviderError) as exc:
            msg = exc.message
            if wrote_mutation:
                msg += (
                    " Earlier write operations in this turn may have committed — "
                    "please check your cart or orders before retrying."
                )
                # Best-effort authoritative cart reconciliation after post-write failure.
                try:
                    async with self._build_mcp_client(
                        bearer_token,
                        timeout_seconds=min(5.0, max(1.0, remaining_budget())),
                    ) as recon_mcp:
                        rc = await recon_mcp.call_tool("view_cart", {})
                        record_trace(recon_mcp.traces[-1])
                        rc_full = rc.server_data if rc.server_data is not None else rc.data
                        if rc.ok and rc_full:
                            snap = CartSnapshot.model_validate(rc_full)
                            last_cart_version = snap.version
                            yield CartUpdatedEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                cart=snap,
                            )
                except Exception:
                    pass
            yield ErrorEvent(
                conversation_id=snapshot.id,
                turn_id=turn_id,
                seq=next_seq(),
                code=exc.code,
                message=msg,
                retryable=False if wrote_mutation else exc.retryable,
            )
            yield UsageEvent(
                conversation_id=snapshot.id,
                turn_id=turn_id,
                seq=next_seq(),
                usage=TokenUsage(
                    provider=self._provider.provider_name, model_id=self._provider.model_id
                ),
                model_latency_ms=model_latency_ms,
                tool_latency_ms=tool_latency_ms,
                tool_calls_succeeded=tool_calls_ok,
                tool_calls_failed=tool_calls_fail,
            )
            yield DoneEvent(
                conversation_id=snapshot.id,
                turn_id=turn_id,
                seq=next_seq(),
                state=state,
                total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                tool_calls_count=tool_calls_ok + tool_calls_fail,
            )
        finally:
            if not persisted:
                self._store.release_turn_lease_on_error(
                    user_id=user_id,
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    audit_entries=audit_entries,
                )
