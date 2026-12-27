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
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import anyio
from starlette.types import ASGIApp

from app.agent.approval import ApprovalGate
from app.agent.constraints import (
    authorize_cart_mutation_args,
    build_llm_safe_search_view,
    classify_turn_permissions,
    enforce_effective_constraints,
    extract_constraints,
    extract_explicit_delivery_address,
    is_ambiguous_budget_relaxation,
    is_ambiguous_cancel_mention,
    is_cancel_order_intent,
    is_cart_view_intent,
    is_explicit_cart_clear_intent,
    is_make_it_quantity_intent,
    is_remove_one_intent,
    is_remove_referenced_intent,
    is_reset_intent,
    is_track_intent,
    is_vague_discovery_intent,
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
    OrderPlacedEvent,
    OrderPreviewEvent,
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
from app.agent.search_intent import (
    accepts_alternatives,
    dish_words,
    matches_dish,
    named_dish,
    narrows_query,
    restrict_result,
    search_scope,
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
from app.schemas.chat import RecommendationAction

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
_ORDER_SHORT_REF_RE = re.compile(
    r"\b([0-9a-f]{8})(?:…|\.{3})([0-9a-f]{4})\b",
    re.IGNORECASE,
)
_ORDER_EXPLICIT_LIKE_REF_RE = re.compile(
    r"\border\s+(?:id\s+|ref(?:erence)?\s+)?#?([a-f0-9][a-f0-9-]{5,})\b",
    re.IGNORECASE,
)


_FRIENDLY_ORDER_STATUS: dict[str, str] = {
    "PLACED": "placed",
    "ACCEPTED": "accepted by the restaurant",
    "PREPARING": "being prepared",
    "OUT_FOR_DELIVERY": "out for delivery",
    "DELIVERED": "delivered",
    "CANCELLED": "cancelled",
}

_GENERIC_TITLES = frozenset(
    {
        "preview my order",
        "preview order",
        "preview the order",
        "review my order",
        "review order",
        "checkout",
        "check out",
        "place order",
        "place my order",
        "confirm order",
        "view cart",
        "my cart",
        "show my cart",
        "show cart",
        "check cart",
        "track order",
        "track my order",
        "where is my order",
        "where is my food",
        "order status",
        "cancel order",
        "cancel my order",
        "cancel it",
        "can i still cancel it",
        "cancel my latest order",
        "cancel my previous order",
        "track my latest order",
        "track my previous order",
    }
)


def _short_order_ref(raw_id: UUID | str) -> str:
    text = str(raw_id).strip()
    if len(text) <= 14:
        return text
    return f"{text[:8]}…{text[-4:]}"


def _friendly_status_label(status_code: str | None) -> str:
    key = str(status_code or "").strip().upper()
    return _FRIENDLY_ORDER_STATUS.get(key, key.replace("_", " ").lower() or "in progress")


_AMBIGUOUS_ORDINAL_TYPO_RE = re.compile(
    r"^\s*(?:at|ad|an|ah|in|on|of|to)\s+"
    r"(?:the\s+)?(?:first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th)"
    r"(?:\s+(?:one|option|dish))?\s*[.!?]*\s*$",
    re.IGNORECASE,
)


def _is_ambiguous_ordinal_typo(text: str) -> bool:
    """Detect typo/ambiguous leading-preposition ordinal phrases like 'at the first one'."""
    return bool(_AMBIGUOUS_ORDINAL_TYPO_RE.fullmatch(text or ""))


def _is_generic_title(value: str | None) -> bool:
    if not value or not value.strip():
        return True
    normalized = re.sub(r"[.!?]+$", "", value.strip().lower())
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized in _GENERIC_TITLES or normalized.startswith("[action:")


def _upgrade_title_if_generic(
    current_title: str | None,
    *,
    restaurant_name: str | None = None,
    dish_name: str | None = None,
    prefix: str = "Order from",
) -> str | None:
    if not _is_generic_title(current_title):
        return current_title
    rest = (restaurant_name or "").strip()
    dish = (dish_name or "").strip()
    if dish and rest:
        return f"{dish} · {rest}"[:80]
    if rest:
        return f"{prefix} {rest}"[:80]
    return current_title


def _extract_explicit_order_id(text: str) -> UUID | None:
    match = _ORDER_UUID_RE.search(text or "")
    if not match:
        return None
    with contextlib.suppress(ValueError):
        return UUID(match.group(1))
    return None


def _parse_order_placed_at(raw: Any) -> datetime | None:
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    with contextlib.suppress(ValueError, TypeError):
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


_USER_ALLERGEN_MENTIONS: tuple[tuple[str, str], ...] = (
    ("tree_nut", r"\b(?:tree[\s_-]*nuts?|almonds?|cashews?|walnuts?|pistachios?)\b"),
    ("peanut", r"\b(?:peanuts?|groundnuts?)\b"),
    ("dairy", r"\b(?:dairy|milk|lactose|butter|ghee|paneer|cheese|cream)\b"),
    ("gluten", r"\b(?:gluten|wheat)\b"),
    ("soy", r"\b(?:soy|soya)\b"),
    ("egg", r"\b(?:eggs?)\b"),
    ("shellfish", r"\b(?:shellfish|shrimp|prawns?|crab|lobster)\b"),
)


def _active_filter_parts(
    constraints: dict[str, Any],
    *,
    cuisine: str | None = None,
) -> list[str]:
    parts: list[str] = []
    if cuisine:
        parts.append(f"cuisine {cuisine}")
    if constraints.get("city"):
        parts.append(f"in {constraints['city']}")
    if constraints.get("diet"):
        parts.append(str(constraints["diet"]))
    excl = list(constraints.get("exclude_allergens") or [])
    if excl:
        parts.append("excluding " + ", ".join(str(a) for a in excl))
    if constraints.get("max_eta_minutes") is not None:
        parts.append(f"max ETA {constraints['max_eta_minutes']} min")
    if constraints.get("min_spice_level") is not None:
        parts.append(f"min spice {constraints['min_spice_level']}/5")
    if constraints.get("max_spice_level") is not None:
        parts.append(f"max spice {constraints['max_spice_level']}/5")
    return parts


def _format_empty_search_message(
    constraints: dict[str, Any],
    *,
    cuisine: str | None,
    exact_dish: str | None,
    quantity: int,
    effective_budget: str | None,
    allergen_note: str,
) -> str:
    parts = _active_filter_parts(constraints, cuisine=cuisine)
    filters = f" ({', '.join(parts)})" if parts else ""
    portions = f" for {quantity} portions" if quantity > 1 else ""
    budget = f" within your ₹{Decimal(effective_budget):.2f} budget" if effective_budget else ""
    subject = f"No open options for {exact_dish}" if exact_dish else "No open options"
    if exact_dish:
        prompt = "Would you like me to look for alternatives with the same constraints?"
    elif quantity > 1 and budget:
        prompt = "Would you like to check a smaller quantity?"
    else:
        prompt = "Would you like to adjust your budget, quantity, cuisine, or other preferences?"
    return f"{subject} matched your filters{portions}{budget}{filters}.{allergen_note} {prompt}"


def _allergen_filter_note(exclusions: list[str], saved: tuple[str, ...]) -> str:
    if not exclusions:
        return ""
    labels = ", ".join(code.replace("_", " ") for code in exclusions)
    source = "saved" if set(exclusions).issubset(saved) else "active"
    return (
        f" Your {source} allergen exclusions include {labels}, so this search excludes "
        "dishes with those catalogue tags."
    )


def _conflicting_allergens_in_message(
    user_message: str,
    constraints: dict[str, Any],
) -> list[str]:
    """Return active excluded allergen codes explicitly referenced in the user's request."""
    excl = {str(a).strip().lower() for a in (constraints.get("exclude_allergens") or []) if a}
    if not excl:
        return []
    low = (user_message or "").lower()
    return [code for code, pat in _USER_ALLERGEN_MENTIONS if code in excl and re.search(pat, low)]


def _format_order_choice_lines(orders: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for o in orders[:5]:
        short_ref = _short_order_ref(o["order_id"])
        rest = o.get("restaurant_name") or "Restaurant"
        status_label = _friendly_status_label(o.get("status"))
        items = (o.get("items_summary") or "").strip()
        item_part = f" — {items}" if items else ""
        total_raw = o.get("total")
        total_part = f" · {_format_inr_concise(total_raw)}" if total_raw not in (None, "") else ""
        lines.append(f"- {rest} (ref {short_ref}){item_part}{total_part} · {status_label}")
    return "\n".join(lines)


def _extract_short_order_ref(text: str) -> tuple[str, str] | None:
    match = _ORDER_SHORT_REF_RE.search(text or "")
    if not match:
        return None
    return match.group(1).lower(), match.group(2).lower()


async def _fetch_user_orders_brief(
    store: ConversationStoreProtocol,
    *,
    user_id: UUID,
    limit: int = 25,
) -> list[dict[str, Any]] | None:
    list_fn = getattr(store, "list_user_orders_brief", None)
    if not callable(list_fn):
        return None
    fetched = await anyio.to_thread.run_sync(lambda: list_fn(user_id=user_id, limit=limit))
    return fetched if isinstance(fetched, list) else None


async def _fetch_active_orders_brief(
    store: ConversationStoreProtocol,
    *,
    user_id: UUID,
) -> list[dict[str, Any]] | None:
    list_fn = getattr(store, "list_active_orders_brief", None)
    if not callable(list_fn):
        return None
    fetched = await anyio.to_thread.run_sync(lambda: list_fn(user_id=user_id))
    return fetched if isinstance(fetched, list) else None


async def _check_owned_order(
    store: ConversationStoreProtocol,
    *,
    user_id: UUID,
    order_id: UUID,
) -> bool | None:
    fn = getattr(store, "has_owned_order", None)
    if not callable(fn):
        return None
    return bool(await anyio.to_thread.run_sync(lambda: fn(user_id=user_id, order_id=order_id)))


async def _find_owned_short_ref(
    store: ConversationStoreProtocol,
    *,
    user_id: UUID,
    prefix: str,
    suffix: str,
) -> list[dict[str, Any]] | None:
    fn = getattr(store, "find_owned_orders_by_short_ref", None)
    if not callable(fn):
        return None
    matched = await anyio.to_thread.run_sync(
        lambda: fn(user_id=user_id, prefix=prefix, suffix=suffix)
    )
    return matched if isinstance(matched, list) else None


def _resolve_order_reference(
    *,
    message: str,
    active_order_id: UUID | None,
    orders: list[dict[str, Any]] | None,
    all_active_orders: list[dict[str, Any]] | None = None,
    active_order_owned: bool | None = None,
    short_ref_matches: list[dict[str, Any]] | None = None,
    intent: str,
) -> tuple[str, UUID | None, str | None, list[str]]:
    """Resolve explicit, short-ref, latest, previous, current, active, or ambiguous refs safely.

    Returns (outcome, order_id, clarification_or_message, candidate_ids).
    outcome in {"resolved", "clarify", "none"}.
    """
    explicit = _extract_explicit_order_id(message)
    if explicit is not None:
        return "resolved", explicit, None, []

    short_parts = _extract_short_order_ref(message)
    if short_parts is not None:
        if short_ref_matches is not None:
            matches = short_ref_matches
        elif orders:
            prefix, suffix = short_parts
            matches = [
                o
                for o in orders
                if str(o["order_id"]).lower().startswith(prefix)
                and str(o["order_id"]).lower().endswith(suffix)
            ]
        else:
            matches = []
        if len(matches) == 1:
            return "resolved", UUID(str(matches[0]["order_id"])), None, []
        if len(matches) > 1:
            return (
                "clarify",
                None,
                "Multiple orders match that shortened reference. "
                "Please specify the full order ID.\n" + _format_order_choice_lines(matches),
                [str(o["order_id"]) for o in matches[:5]],
            )
        return "none", None, "I couldn't find that order in your account.", []

    # Never fall back silently to active_order_id when an explicit partial/malformed ID fails.
    malformed_m = _ORDER_EXPLICIT_LIKE_REF_RE.search(message or "")
    if malformed_m:
        candidate = malformed_m.group(1)
        explicit_prefix = bool(
            re.search(
                r"\border\s+(?:id|ref(?:erence)?)\s+",
                message or "",
                re.IGNORECASE,
            )
        )
        looks_hex_ref = bool(re.fullmatch(r"[a-f0-9-]{6,}", candidate, re.IGNORECASE))
        if (
            explicit_prefix
            or "#" in malformed_m.group(0)
            or any(ch.isdigit() for ch in candidate)
            or "-" in candidate
            or looks_hex_ref
        ):
            return (
                "none",
                None,
                "I couldn't find an order matching that reference in your account. "
                "Please share the full order ID or open My orders.",
                [],
            )

    low = (message or "").strip().lower()
    wants_latest = bool(re.search(r"\b(?:latest|last|newest|most\s+recent)\b", low))
    wants_previous = bool(re.search(r"\b(?:previous|earlier|older|prior)\b", low))
    wants_current = bool(re.search(r"\bcurrent\b", low))

    if orders is None:
        if active_order_id is not None:
            return "resolved", active_order_id, None, []
        return (
            "clarify",
            None,
            (
                "Which order would you like me to check? "
                "Share the order reference or open My orders to pick one."
            ),
            [],
        )

    if not orders:
        return "none", None, "You don't have any orders yet.", []

    owned_map: dict[str, dict[str, Any]] = {str(o["order_id"]): o for o in orders}
    active_orders = (
        all_active_orders
        if all_active_orders is not None
        else [o for o in orders if not o.get("is_terminal")]
    )
    parsed_times = [_parse_order_placed_at(o.get("placed_at")) for o in orders]
    top_time = parsed_times[0]
    tied_latest = (
        [o for o, ts in zip(orders, parsed_times, strict=True) if ts == top_time]
        if top_time is not None
        else orders
    )

    if wants_latest:
        if len(orders) >= 2 and (top_time is None or len(tied_latest) > 1):
            verb = "cancel" if intent == "cancel" else "track"
            return (
                "clarify",
                None,
                f"Multiple orders share the exact same placement time, so I can't tell which "
                f"one is the latest. Which order would you like to {verb}?\n"
                + _format_order_choice_lines(tied_latest),
                [str(o["order_id"]) for o in tied_latest[:5]],
            )
        return "resolved", UUID(str(orders[0]["order_id"])), None, []

    if wants_previous:
        if len(orders) < 2:
            return (
                "none",
                None,
                "You only have one order so far, so there isn't a previous order to reference.",
                [],
            )
        if top_time is None or len(tied_latest) > 1:
            verb = "cancel" if intent == "cancel" else "track"
            return (
                "clarify",
                None,
                f"Multiple orders share the exact same latest placement time, so I can't tell "
                f"which one is the previous order. Which order would you like to {verb}?\n"
                + _format_order_choice_lines(tied_latest),
                [str(o["order_id"]) for o in tied_latest[:5]],
            )
        prev_time = parsed_times[1]
        tied_prev = (
            [o for o, ts in zip(orders[1:], parsed_times[1:], strict=True) if ts == prev_time]
            if prev_time is not None
            else orders[1:]
        )
        if len(orders) >= 3 and (prev_time is None or len(tied_prev) > 1):
            return (
                "clarify",
                None,
                "Multiple earlier orders share the same placement time. "
                "Which one do you mean?\n" + _format_order_choice_lines(tied_prev),
                [str(o["order_id"]) for o in tied_prev[:5]],
            )
        if active_order_id is not None and str(active_order_id) == str(orders[0]["order_id"]):
            return "resolved", UUID(str(orders[1]["order_id"])), None, []
        if len(orders) == 2:
            return "resolved", UUID(str(orders[1]["order_id"])), None, []
        older = orders[1:]
        return (
            "clarify",
            None,
            "You have multiple earlier orders. Which one do you mean?\n"
            + _format_order_choice_lines(older),
            [str(o["order_id"]) for o in older[:5]],
        )

    # Explicit "current order" resolves strictly among nonterminal orders.
    if wants_current:
        if len(active_orders) == 1:
            return "resolved", UUID(str(active_orders[0]["order_id"])), None, []
        if len(active_orders) > 1:
            verb = "cancel" if intent == "cancel" else "check"
            return (
                "clarify",
                None,
                f"You have {len(active_orders)} active orders. "
                f"Which one would you like to {verb}?\n"
                + _format_order_choice_lines(active_orders),
                [str(o["order_id"]) for o in active_orders[:5]],
            )
        if active_order_id is not None and str(active_order_id) in owned_map:
            return "resolved", active_order_id, None, []
        if len(orders) == 1:
            return "resolved", UUID(str(orders[0]["order_id"])), None, []
        return (
            "clarify",
            None,
            "None of your orders are currently active. Recent orders:\n"
            + _format_order_choice_lines(orders),
            [str(o["order_id"]) for o in orders[:5]],
        )

    # Check whether this session's active_order_id still belongs to the authenticated user
    # (uses full DB ownership probe when available, never truncated by the recent-25 window).
    is_active_owned = (
        active_order_owned
        if active_order_owned is not None
        else (active_order_id is not None and str(active_order_id) in owned_map)
    )
    if active_order_id is not None and is_active_owned:
        return "resolved", active_order_id, None, []

    if len(active_orders) == 1:
        return "resolved", UUID(str(active_orders[0]["order_id"])), None, []

    if len(active_orders) > 1:
        verb = "cancel" if intent == "cancel" else "check"
        return (
            "clarify",
            None,
            f"You have {len(active_orders)} active orders. Which one would you like to {verb}?\n"
            + _format_order_choice_lines(active_orders),
            [str(o["order_id"]) for o in active_orders[:5]],
        )

    # All orders are terminal (delivered or cancelled).
    if len(orders) == 1:
        return "resolved", UUID(str(orders[0]["order_id"])), None, []

    if intent == "cancel":
        return (
            "clarify",
            None,
            "None of your orders are currently active. Recent orders:\n"
            + _format_order_choice_lines(orders),
            [str(o["order_id"]) for o in orders[:5]],
        )
    return (
        "clarify",
        None,
        "You don't have an active order right now. Which past order would you like to check?\n"
        + _format_order_choice_lines(orders),
        [str(o["order_id"]) for o in orders[:5]],
    )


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
    short_ref = _short_order_ref(str(track.get("order_id") or ""))
    status_code = str(track.get("status") or "").upper()
    status_label = _friendly_status_label(status_code)
    eta_rem = est.get("eta_remaining_minutes")
    rest_name = rest.get("name") or "the restaurant"
    if status_code == "CANCELLED":
        return (
            f"Your order from {rest_name} (ref {short_ref}) has been cancelled. "
            "No real payment was charged."
        )
    if status_code == "DELIVERED":
        return f"Your order from {rest_name} (ref {short_ref}) has been delivered."
    cancel_note = (
        "You can still cancel it." if track.get("can_cancel") else "It can no longer be cancelled."
    )
    eta_part = (
        f" (est. {eta_rem} min remaining)" if isinstance(eta_rem, int) and eta_rem > 0 else ""
    )
    return (
        f"Your order from {rest_name} (ref {short_ref}) is currently {status_label}"
        f"{eta_part}. {cancel_note}"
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


def _safe_str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = redact_sensitive_payload(str(value))
    return text if isinstance(text, str) else str(text)


def _format_inr_concise(value: Any) -> str:
    try:
        dec = Decimal(str(value))
    except Exception:
        return f"₹{value}"
    quantized = dec.quantize(Decimal("0.01"))
    if quantized == quantized.to_integral_value():
        return f"₹{int(quantized):,}"
    return f"₹{quantized:,.2f}"


def _scrub_error_details(details: Any) -> dict[str, Any]:
    """Keep only bounded, safe, non-secret structured error metadata for UI display."""
    if not isinstance(details, dict):
        return {}
    allowed_keys = {
        "issues",
        "dish_ids",
        "dish_name",
        "restaurant_name",
        "restaurant_id",
        "projected_total",
        "budget",
        "requested_budget",
        "budget_strict_under",
        "over_by",
        "estimated_eta_minutes",
        "max_eta_minutes",
        "attempted_quantity",
        "unit_price",
        "preserved_quantity",
        "preserved_total",
    }
    redacted = redact_sensitive_payload(details)
    if not isinstance(redacted, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in redacted.items():
        if k not in allowed_keys or v is None:
            continue
        if isinstance(v, (bool, int, float)):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v[:160]
        elif isinstance(v, list):
            out[k] = [str(item)[:64] for item in v[:8] if item is not None]
    return out


def _attach_budget_language(details: dict[str, Any], constraints: dict[str, Any]) -> None:
    """Attach authoritative requested budget wording metadata when binding cap matches."""
    raw_cap = details.get("budget")
    active_cap = constraints.get("budget")
    requested = constraints.get("requested_budget")
    if raw_cap is None or active_cap is None or requested is None:
        return
    try:
        if Decimal(str(raw_cap)) != Decimal(str(active_cap)):
            return
    except (ArithmeticError, ValueError, TypeError):
        return
    details["requested_budget"] = str(requested)[:32]
    details["budget_strict_under"] = bool(constraints.get("budget_strict_under"))


def _project_tool_activity_entry(trace: ToolExecutionTrace) -> dict[str, Any]:
    """Strictly allowlisted, redacted UI history entry for one tool invocation."""
    blocked_arg_keys = {
        "confirmation_id",
        "extra_approval_token",
        "token",
        "bearer",
        "authorization",
        "password",
        "secret",
        "api_key",
    }
    raw_args = redact_sensitive_payload(trace.sanitized_args or {})
    safe_args = (
        {
            str(k): v
            for k, v in list(raw_args.items())[:10]
            if str(k).lower() not in blocked_arg_keys and v is not None
        }
        if isinstance(raw_args, dict)
        else {}
    )
    raw_summary = redact_sensitive_payload(trace.sanitized_summary or {})
    safe_summary = (
        {
            str(k): v
            for k, v in list(raw_summary.items())[:10]
            if str(k).lower() not in blocked_arg_keys and v is not None
        }
        if isinstance(raw_summary, dict)
        else {}
    )
    return {
        "tool_call_id": str(trace.call_id)[:64],
        "tool_name": str(trace.tool_name)[:64],
        "status": "success" if trace.ok else "error",
        "latency_ms": max(0, int(trace.latency_ms)),
        "sanitized_args": safe_args,
        "sanitized_summary": safe_summary,
        "error_code": str(trace.error_code)[:64] if trace.error_code else None,
        "error_message": str(redact_sensitive_payload(trace.error_message))[:240]
        if trace.error_message
        else None,
        "truncated": bool(trace.truncated),
    }


def _build_search_summary_text(structured: dict[str, Any]) -> str:
    """Compute a concise, strictly factual summary without IDs or global-subset claims."""
    restaurants = structured.get("restaurants") or []
    dishes: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for r in restaurants:
        for d in r.get("matching_dishes") or []:
            dishes.append((r, d))

    rest_count = len(restaurants)
    dish_count = len(dishes)
    total_kitchens = int(structured.get("total") or rest_count)
    is_bounded = bool(structured.get("has_more")) or total_kitchens > rest_count

    if dish_count == 0:
        return "No dishes matched this search."

    noun_opt = "option" if dish_count == 1 else "options"
    noun_kit = "open kitchen" if rest_count == 1 else "open kitchens"
    intro = (
        f"I found {dish_count} {noun_opt} across {rest_count} {noun_kit} matching your "
        "selected preferences"
    )
    if is_bounded:
        intro += f" (showing {rest_count} of {total_kitchens} matching kitchens)"
    intro += "."

    if dish_count == 1:
        _, only = dishes[0]
        eta = only.get("eta_minutes")
        price_str = _format_inr_concise(only.get("estimated_total") or only.get("price"))
        eta_part = f", estimated in {eta} min" if isinstance(eta, int) and eta > 0 else ""
        return f"{intro} {only.get('name')} is {price_str}{eta_part}."

    valid_eta = [
        (int(d["eta_minutes"]), Decimal(str(d.get("estimated_total") or d.get("price") or "0")), d)
        for _, d in dishes
        if isinstance(d.get("eta_minutes"), int) and int(d["eta_minutes"]) > 0
    ]
    if not valid_eta:
        return intro

    min_eta = min(item[0] for item in valid_eta)
    fastest_ties = [item for item in valid_eta if item[0] == min_eta]
    scope = "Among these results, the" if is_bounded else "The"
    if len(fastest_ties) == 1:
        _, f_price, f_dish = fastest_ties[0]
        return (
            f"{intro} {scope} fastest is {f_dish.get('name')} at "
            f"{_format_inr_concise(f_price)} (~{min_eta} min)."
        )
    return f"{intro} {scope} fastest shown options arrive in about {min_eta} min."


def _build_menu_summary_text(structured: dict[str, Any]) -> str:
    """Compute a concise, ID-free summary for menu cards."""
    restaurant = structured.get("restaurant") or {}
    items = structured.get("items") or []
    name = restaurant.get("name") or "this kitchen"
    count = len(items)
    if count == 0:
        return f"No menu items are currently available to display for {name}."
    noun = "dish" if count == 1 else "dishes"
    total = int(structured.get("total") or count)
    shown_note = (
        f" (showing {count} of {total})" if structured.get("has_more") or total > count else ""
    )
    return (
        f"Here is the menu for {name} — {count} {noun}{shown_note}. "
        "Items that conflict with your preferences are marked clearly."
    )


def _project_search_structured_data(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Strictly allowlisted, redacted, bounded projection for interactive search cards."""
    if not isinstance(raw, dict):
        return None
    raw_restaurants = raw.get("restaurants")
    if not isinstance(raw_restaurants, list):
        return None
    restaurants: list[dict[str, Any]] = []
    for r in raw_restaurants[:10]:
        if not isinstance(r, dict):
            continue
        raw_dishes = r.get("matching_dishes")
        dishes: list[dict[str, Any]] = []
        if isinstance(raw_dishes, list):
            for d in raw_dishes[:5]:
                if not isinstance(d, dict):
                    continue
                allergens_raw = d.get("allergens")
                dishes.append(
                    {
                        "id": _safe_str_or_none(d.get("id")) or "",
                        "name": _safe_str_or_none(d.get("name")) or "",
                        "price": _safe_str_or_none(d.get("price")) or "0.00",
                        "rating": _safe_str_or_none(d.get("rating")) or "0.0",
                        "veg_type": _safe_str_or_none(d.get("veg_type")) or "veg",
                        "jain_friendly": bool(d.get("jain_friendly")),
                        "spice_level": int(d.get("spice_level") or 0),
                        "allergens": (
                            [_safe_str_or_none(a) or "" for a in allergens_raw[:7] if a is not None]
                            if isinstance(allergens_raw, list)
                            else []
                        ),
                        "prep_minutes": int(d.get("prep_minutes") or 0),
                        "eta_minutes": int(d.get("eta_minutes") or 0),
                        "estimated_total": _safe_str_or_none(d.get("estimated_total")) or "0.00",
                    }
                )
        restaurants.append(
            {
                "id": _safe_str_or_none(r.get("id")) or "",
                "name": _safe_str_or_none(r.get("name")) or "",
                "city": _safe_str_or_none(r.get("city")) or "",
                "cuisine": _safe_str_or_none(r.get("cuisine")) or "",
                "rating": _safe_str_or_none(r.get("rating")) or "0.0",
                "is_open": bool(r.get("is_open")),
                "eta_minutes": int(r.get("eta_minutes") or 0),
                "delivery_fee": _safe_str_or_none(r.get("delivery_fee")) or "0.00",
                "matching_dish_count": int(r.get("matching_dish_count") or len(dishes)),
                "matching_dishes": dishes,
            }
        )
    projected = {
        "kind": "search_results",
        "city": _safe_str_or_none(raw.get("city")) or "",
        "used_city_fallback": bool(raw.get("used_city_fallback")),
        "effective_budget": _safe_str_or_none(raw.get("effective_budget")),
        "quantity": int(raw.get("quantity") or 1),
        "total": int(raw.get("total") or len(restaurants)),
        "has_more": bool(raw.get("has_more")),
        "restaurants": restaurants,
    }
    projected["summary_text"] = _build_search_summary_text(projected)
    return projected


def _project_menu_structured_data(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Strictly allowlisted, redacted, bounded projection for interactive menu cards."""
    if not isinstance(raw, dict):
        return None
    r = raw.get("restaurant")
    raw_items = raw.get("items")
    if not isinstance(r, dict) or not isinstance(raw_items, list):
        return None
    items: list[dict[str, Any]] = []
    for item in raw_items[:25]:
        if not isinstance(item, dict):
            continue
        allergens_raw = item.get("allergens")
        blocked_raw = item.get("blocked_reasons")
        items.append(
            {
                "dish_id": _safe_str_or_none(item.get("dish_id")) or "",
                "name": _safe_str_or_none(item.get("name")) or "",
                "price": _safe_str_or_none(item.get("price")) or "0.00",
                "rating": _safe_str_or_none(item.get("rating")) or "0.0",
                "veg_type": _safe_str_or_none(item.get("veg_type")) or "veg",
                "jain_friendly": bool(item.get("jain_friendly")),
                "spice_level": int(item.get("spice_level") or 0),
                "allergens": (
                    [_safe_str_or_none(a) or "" for a in allergens_raw[:7] if a is not None]
                    if isinstance(allergens_raw, list)
                    else []
                ),
                "prep_minutes": int(item.get("prep_minutes") or 0),
                "eta_minutes": (
                    int(item["eta_minutes"]) if item.get("eta_minutes") is not None else None
                ),
                "compatible_with_profile": bool(item.get("compatible_with_profile", True)),
                "blocked_reasons": (
                    [_safe_str_or_none(b) or "" for b in blocked_raw[:8] if b is not None]
                    if isinstance(blocked_raw, list)
                    else []
                ),
            }
        )
    rest_blocked = r.get("blocked_reasons")
    projected = {
        "kind": "menu_results",
        "restaurant": {
            "id": _safe_str_or_none(r.get("id")) or "",
            "name": _safe_str_or_none(r.get("name")) or "",
            "city": _safe_str_or_none(r.get("city")) or "",
            "cuisine": _safe_str_or_none(r.get("cuisine")) or "",
            "rating": _safe_str_or_none(r.get("rating")) or "0.0",
            "is_open": bool(r.get("is_open")),
            "open_hours": _safe_str_or_none(r.get("open_hours")) or "",
            "eta_minutes": int(r["eta_minutes"]) if r.get("eta_minutes") is not None else None,
            "blocked_reasons": (
                [_safe_str_or_none(b) or "" for b in rest_blocked[:8] if b is not None]
                if isinstance(rest_blocked, list)
                else []
            ),
        },
        "items": items,
        "total": int(raw.get("total") or len(items)),
        "limit": int(raw.get("limit") or 25),
        "offset": int(raw.get("offset") or 0),
        "has_more": bool(raw.get("has_more")),
        "effective_budget": _safe_str_or_none(raw.get("effective_budget")),
        "uses_city_fallback": bool(raw.get("uses_city_fallback")),
    }
    projected["summary_text"] = _build_menu_summary_text(projected)
    return projected


def _card_items(card: RecommendationAction, rows: list[dict], constraints: dict) -> list[dict]:
    """Resolve only the requested menu scope using authoritative MCP rows."""
    deadline = constraints.get("max_eta_minutes")
    matches = []
    for item in rows:
        if deadline is not None and (
            item.get("eta_minutes") is None or item["eta_minutes"] > int(deadline)
        ):
            continue
        same = item["dish_id"] == card.dish_id
        if card.operation in {"details", "add_one"} and not same:
            continue
        if card.operation == "alternatives" and same:
            continue
        if card.operation in {"alternatives", "add_one"}:
            if item["blocked_reasons"] or not item["compatible_with_profile"]:
                continue
            if (
                not int(constraints.get("min_spice_level") or 0)
                <= item["spice_level"]
                <= int(
                    constraints["max_spice_level"]
                    if constraints.get("max_spice_level") is not None
                    else 5
                )
            ):
                continue
        matches.append(item)
    return matches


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
        user_display_text: str | None = None,
        recommendation_action: RecommendationAction | None = None,
        conversation_id: UUID | None = None,
        approval_action: ApprovalAction | None = None,
        profile_budget: Decimal | None = None,
        profile_allergens: tuple[str, ...] = (),
        on_before_mutation: Callable[[], Awaitable[None]] | None = None,
        on_before_place_order: Callable[[UUID, UUID, str], Awaitable[None]] | None = None,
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

        # Phase 1 (short DB transaction): load/create session & acquire turn lease off event loop.
        snapshot = await anyio.to_thread.run_sync(
            lambda: self._store.load_or_create_session(
                user_id=user_id,
                conversation_id=conversation_id,
                max_history=settings.agent_max_history_messages,
                ttl_hours=settings.agent_session_ttl_hours,
            )
        )
        expected_version = await anyio.to_thread.run_sync(
            lambda: self._store.acquire_turn_lease(
                user_id=user_id,
                conversation_id=snapshot.id,
                turn_id=turn_id,
                lease_seconds=self._turn_deadline_s + 15.0,
                expected_version=snapshot.version,
            )
        )

        # Mutable working state committed in one short transaction at turn end.
        state: ConversationState = snapshot.state
        title = snapshot.title or (cleaned_message[:80] if cleaned_message else None)
        active_order_id = snapshot.active_order_id
        last_cart_version = snapshot.last_cart_version
        constraints = dict(snapshot.constraints)
        display_context = dict(snapshot.display_context)
        previous_alternative_search = display_context.pop("alternative_search", None)
        pending_clarification: dict[str, Any] | None = None
        pending_approval = snapshot.pending_approval
        new_messages: list[tuple[MessageRole, str, dict[str, Any] | None]] = []
        audit_entries: list[ToolAuditEntry] = []
        ui_tool_activity: list[dict[str, Any]] = []
        ui_recommendations: list[dict[str, Any]] = []
        ui_order_preview: dict[str, Any] | None = None
        ui_errors_by_tool: dict[str, dict[str, Any]] = {}
        model_latency_ms = 0
        tool_latency_ms = 0
        tool_calls_ok = 0
        tool_calls_fail = 0
        wrote_mutation = False
        persisted = False
        recorded_trace_ids: set[str] = set()
        active_mcp_clients: list[McpToolClient] = []

        async def verify_lease_and_deadline(*, before_mutation: bool = False) -> None:
            if not has_budget_for_call():
                raise ProviderTimeoutError(
                    "Turn time budget exhausted before continuing; please check your state."
                )
            verify_fn = getattr(self._store, "verify_turn_lease_active", None)
            if before_mutation and callable(verify_fn):
                ok = await anyio.to_thread.run_sync(
                    lambda: verify_fn(
                        user_id=user_id,
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                    )
                )
                if not ok:
                    raise AgentError(
                        status_code=409,
                        code="TURN_CONFLICT",
                        message="Turn lease expired or was superseded before dispatch.",
                        retryable=False,
                    )

        cleaned_display = (user_display_text or "").strip() or None
        if cleaned_message:
            user_meta = {"display_text": cleaned_display[:500]} if cleaned_display else None
            new_messages.append(("user", cleaned_message, user_meta))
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
            if trace.call_id in recorded_trace_ids:
                return
            recorded_trace_ids.add(trace.call_id)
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
            if len(ui_tool_activity) < 10:
                ui_tool_activity.append(_project_tool_activity_entry(trace))

        def flush_unrecorded_traces() -> None:
            for client in active_mcp_clients:
                for tr in client.traces:
                    record_trace(tr)

        async def save_turn(
            assistant_text: str,
            structured: dict[str, Any] | None = None,
        ) -> None:
            nonlocal persisted
            flush_unrecorded_traces()
            merged_structured: dict[str, Any] = dict(structured) if structured else {}
            if ui_tool_activity:
                merged_structured.setdefault("tool_activity", list(ui_tool_activity[:10]))
            if ui_recommendations:
                merged_structured.setdefault("recommendations", list(ui_recommendations[:4]))
            if ui_errors_by_tool:
                unresolved_list = list(ui_errors_by_tool.values())
                merged_structured.setdefault("error_meta", unresolved_list[-1])
                merged_structured.setdefault("unresolved_errors", unresolved_list)
            payload_to_save = merged_structured or None
            if assistant_text or payload_to_save is not None:
                new_messages.append(("assistant", assistant_text, payload_to_save))
            turn_payload = TurnSavePayload(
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
            await anyio.to_thread.run_sync(lambda: self._store.save_and_release_turn(turn_payload))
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
                active_mcp_clients.append(mcp)

                async def _gated_before_mutation() -> None:
                    await verify_lease_and_deadline(before_mutation=True)
                    if on_before_mutation is not None:
                        await on_before_mutation()

                async def _gated_before_place_order(
                    conv_id: UUID, preview_ref: UUID, confirmation_digest: str
                ) -> None:
                    await verify_lease_and_deadline(before_mutation=True)
                    if on_before_place_order is not None:
                        await on_before_place_order(conv_id, preview_ref, confirmation_digest)
                    elif on_before_mutation is not None:
                        await on_before_mutation()

                # Step A: Deterministic ApprovalGate runs strictly before any LLM call.
                gate = await self._approval_gate.evaluate_and_execute(
                    snapshot=snapshot,
                    turn_id=turn_id,
                    user_message=cleaned_message,
                    approval_action=approval_action,
                    mcp=mcp,
                    seq_fn=next_seq,
                    on_before_mutation=_gated_before_mutation,
                    on_before_place_order=(
                        _gated_before_place_order if on_before_place_order is not None else None
                    ),
                )
                for trace in gate.traces or []:
                    record_trace(trace)
                if gate.handled:
                    state = gate.state
                    pending_approval = gate.pending_approval
                    active_order_id = gate.active_order_id
                    last_cart_version = gate.last_cart_version
                    placed_struct: dict[str, Any] | None = None
                    for ev in gate.events or []:
                        if isinstance(ev, OrderPlacedEvent):
                            title = _upgrade_title_if_generic(
                                title,
                                restaurant_name=ev.restaurant_name,
                                prefix="Order from",
                            )
                            placed_struct = {
                                "placed_order": {
                                    "order_id": str(ev.order_id),
                                    "status": ev.status,
                                    "restaurant_name": ev.restaurant_name,
                                    "total": f"{ev.total:.2f}",
                                    "estimated_eta_minutes": ev.estimated_eta_minutes,
                                }
                            }
                        yield ev
                    await save_turn(gate.assistant_text, structured=placed_struct)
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
                    await anyio.to_thread.run_sync(
                        lambda: self._store.clear_pending_approval_on_edit(
                            user_id=user_id,
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                        )
                    )
                    pending_approval = None
                    state = "CART_ACTIVE" if last_cart_version else "IDLE"

                # Card turns never enter the free-form intent parser or model loop.
                if recommendation_action is not None:
                    card = recommendation_action

                    def envelope():
                        return dict(conversation_id=snapshot.id, turn_id=turn_id, seq=next_seq())

                    menu_args = enforce_effective_constraints(
                        {"restaurant_id": card.restaurant_id, "limit": 25},
                        constraints,
                        is_menu=True,
                    )
                    cid = "card_" + uuid4().hex
                    yield ToolCallStartEvent(
                        **envelope(),
                        tool_call_id=cid,
                        tool_name="get_menu",
                        sanitized_args={"restaurant_id": card.restaurant_id},
                    )
                    result = await mcp.call_tool("get_menu", menu_args, tool_call_id=cid)
                    record_trace(mcp.traces[-1])
                    menu = result.server_data or result.data or {}
                    msg = "I couldn't verify this selection. Please refresh the menu."
                    state = "IDLE"
                    if not result.ok:
                        yield ToolCallErrorEvent(
                            **envelope(),
                            tool_call_id=cid,
                            tool_name="get_menu",
                            latency_ms=result.latency_ms,
                            error_code=result.error_code or "TOOL_ERROR",
                            message=msg,
                        )
                    else:
                        rows = list(menu["items"])
                        if (
                            card.operation in {"details", "add_one"}
                            and menu.get("has_more")
                            and not any(i["dish_id"] == card.dish_id for i in rows)
                        ):
                            offset = int(menu.get("offset") or 0) + len(rows)
                            for _ in range(3):
                                page_args = enforce_effective_constraints(
                                    {
                                        "restaurant_id": card.restaurant_id,
                                        "limit": 25,
                                        "offset": offset,
                                    },
                                    constraints,
                                    is_menu=True,
                                )
                                page_res = await mcp.call_tool("get_menu", page_args)
                                record_trace(mcp.traces[-1])
                                if not page_res.ok:
                                    break
                                page_menu = page_res.server_data or page_res.data or {}
                                page_items = page_menu.get("items") or []
                                rows.extend(page_items)
                                if (
                                    any(i["dish_id"] == card.dish_id for i in page_items)
                                    or not page_menu.get("has_more")
                                    or not page_items
                                ):
                                    break
                                offset += len(page_items)
                        valid = menu["restaurant"]["id"] == card.restaurant_id and (
                            card.operation == "menu"
                            or any(i["dish_id"] == card.dish_id for i in rows)
                        )
                        eligible = _card_items(card, rows, constraints) if valid else []
                        projection = None
                        if valid and card.operation != "add_one":
                            projection = _project_menu_structured_data(
                                dict(menu, items=eligible, total=len(eligible))
                            )
                            if projection:
                                ui_recommendations.append(projection)
                                if len(ui_recommendations) > 4:
                                    del ui_recommendations[:-4]
                                msg = projection["summary_text"]
                        elif valid and card.operation == "add_one" and not eligible:
                            state = "CART_ACTIVE" if last_cart_version else "IDLE"
                            msg = (
                                "This dish isn't eligible under your current restrictions "
                                "or availability."
                            )
                        yield ToolCallResultEvent(
                            **envelope(),
                            tool_call_id=cid,
                            tool_name="get_menu",
                            latency_ms=result.latency_ms,
                            structured_data=projection,
                        )
                        if card.operation == "add_one" and eligible:
                            args = enforce_effective_constraints(
                                dict(
                                    mode="increment",
                                    dish_id=card.dish_id,
                                    restaurant_id=card.restaurant_id,
                                    quantity=1,
                                ),
                                constraints,
                            )
                            await _gated_before_mutation()
                            cid = "card_" + uuid4().hex
                            yield ToolCallStartEvent(
                                **envelope(),
                                tool_call_id=cid,
                                tool_name="add_to_cart",
                                sanitized_args=args,
                            )
                            wrote_mutation = True
                            added = await mcp.call_tool("add_to_cart", args, tool_call_id=cid)
                            record_trace(mcp.traces[-1])
                            if added.ok:
                                cart = CartSnapshot.model_validate(
                                    (added.server_data or added.data)["cart"]
                                )
                                last_cart_version = cart.version
                                state = "CART_ACTIVE"
                                msg = "Added one portion to your cart."
                                yield ToolCallResultEvent(
                                    **envelope(),
                                    tool_call_id=cid,
                                    tool_name="add_to_cart",
                                    latency_ms=added.latency_ms,
                                )
                                yield CartUpdatedEvent(**envelope(), cart=cart)
                            else:
                                msg = added.error_message or "I couldn't add this item."
                                yield ToolCallErrorEvent(
                                    **envelope(),
                                    tool_call_id=cid,
                                    tool_name="add_to_cart",
                                    latency_ms=added.latency_ms,
                                    error_code=added.error_code or "TOOL_ERROR",
                                    message=msg,
                                )
                    yield TextDeltaEvent(**envelope(), text=msg)
                    await save_turn(msg)
                    yield DoneEvent(
                        **envelope(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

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
                            await _gated_before_mutation()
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
                    await save_turn(msg)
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
                prev_budget_str = (
                    str(constraints["budget"]) if constraints.get("budget") is not None else None
                )
                budget_reset_note = ""
                delta = extract_constraints(cleaned_message)
                if (
                    prev_budget_str is not None
                    and delta.budget is None
                    and not delta.explicit_reset_budget
                    and is_ambiguous_budget_relaxation(cleaned_message, has_active_budget=True)
                ):
                    if profile_budget is not None and Decimal(prev_budget_str) == profile_budget:
                        question = (
                            f"Your saved ₹{prev_budget_str} profile budget is still active. "
                            "Would you like to keep it, or update it in Preferences?"
                        )
                    else:
                        profile_clause = (
                            f" (restoring your saved ₹{profile_budget:.2f} profile budget)"
                            if profile_budget is not None
                            else ""
                        )
                        question = (
                            f"Your ₹{prev_budget_str} budget filter is still active. "
                            f"Would you like me to keep it, remove the temporary budget limit"
                            f"{profile_clause}, or set a new amount?"
                        )
                    clar = PendingClarification(question=question, reason="other")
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
                    await save_turn(question)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                constraints = merge_constraints(constraints, delta, profile_budget=profile_budget)
                if delta.explicit_reset_budget:
                    if (
                        profile_budget is not None
                        and prev_budget_str is not None
                        and Decimal(prev_budget_str) != profile_budget
                    ):
                        budget_reset_note = (
                            f"I cleared your temporary ₹{prev_budget_str} budget filter and "
                            f"restored your saved ₹{profile_budget:.2f} profile budget. "
                        )
                    elif profile_budget is not None:
                        budget_reset_note = (
                            f"Your saved ₹{profile_budget:.2f} profile budget still applies — "
                            "update it in Preferences if you'd like to raise or remove it. "
                        )
                    elif prev_budget_str is not None:
                        budget_reset_note = (
                            f"I removed your temporary ₹{prev_budget_str} budget filter. "
                        )
                if delta.diet_clarification:
                    clar = PendingClarification(
                        question=delta.diet_clarification,
                        reason="other",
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
                        text=delta.diet_clarification,
                    )
                    await save_turn(delta.diet_clarification)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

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
                    await save_turn(question)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Step C2: Ambiguous / reported / conditional cancel mentions NEVER mutate.
                if is_ambiguous_cancel_mention(cleaned_message):
                    question = (
                        "I haven't cancelled any order. If you want to cancel an order, please "
                        "confirm clearly which order to cancel (for example, 'Cancel my latest "
                        "order'), or let me know if you'd like to keep it."
                    )
                    clar = PendingClarification(question=question, reason="other")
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
                    await save_turn(question)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Step C3: Dynamic "less spicy" bound from authoritative dish spice_level (H-07).
                if delta.less_spicy_relative:
                    cart_res_ls = await mcp.call_tool("view_cart", {})
                    record_trace(mcp.traces[-1])
                    cart_full_ls = (
                        cart_res_ls.server_data
                        if cart_res_ls.server_data is not None
                        else cart_res_ls.data
                    )
                    cart_items_ls = (
                        (cart_full_ls or {}).get("items") or [] if cart_res_ls.ok else []
                    )
                    prev_opts_ls = list((display_context or {}).get("options") or [])
                    ref_dish_ls: dict[str, Any] | None = None
                    explicit_ls_m = re.search(r"\b(d\d{4})\b", cleaned_message, re.IGNORECASE)
                    if explicit_ls_m:
                        wanted_ls = explicit_ls_m.group(1).upper()
                        for cand_ls in (*cart_items_ls, *prev_opts_ls):
                            cand_did = str(
                                cand_ls.get("dish_id") or cand_ls.get("id") or ""
                            ).upper()
                            if cand_did == wanted_ls:
                                ref_dish_ls = cand_ls
                                break
                    else:
                        if prev_opts_ls:
                            resolved_ls, cands_ls = resolve_option_reference(
                                cleaned_message, prev_opts_ls
                            )
                            if resolved_ls is not None:
                                ref_dish_ls = resolved_ls
                            elif len(cands_ls) > 1:
                                ref_dish_ls = None
                        if ref_dish_ls is None and len(cart_items_ls) > 1:
                            low_ls = cleaned_message.lower()
                            name_hits = [
                                item
                                for item in cart_items_ls
                                if (item.get("name") or item.get("dish_name"))
                                and str(item.get("name") or item.get("dish_name")).lower() in low_ls
                            ]
                            if len(name_hits) == 1:
                                ref_dish_ls = name_hits[0]
                        if ref_dish_ls is None and len(cart_items_ls) == 1:
                            ref_dish_ls = cart_items_ls[0]
                        elif ref_dish_ls is None and len(prev_opts_ls) == 1:
                            ref_dish_ls = prev_opts_ls[0]
                    if ref_dish_ls is None or ref_dish_ls.get("spice_level") is None:
                        cands = [
                            str(i.get("dish_id"))
                            for i in (cart_items_ls or prev_opts_ls)[:5]
                            if i.get("dish_id")
                        ]
                        q_ls = (
                            "Which dish would you like a less spicy alternative for? "
                            "Please specify the dish name or ID."
                        )
                        clar_ls = PendingClarification(
                            question=q_ls,
                            reason="missing_selection" if not cands else "ambiguous_dish_name",
                            candidate_ids=cands,
                        )
                        pending_clarification = clar_ls.model_dump(mode="json")
                        state = "AWAITING_CLARIFICATION"
                        yield ClarificationRequiredEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            clarification=clar_ls,
                        )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=q_ls,
                        )
                        await save_turn(q_ls)
                        yield DoneEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            state=state,
                            total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                            tool_calls_count=tool_calls_ok + tool_calls_fail,
                        )
                        return
                    orig_spice = int(ref_dish_ls["spice_level"])
                    orig_name = str(
                        ref_dish_ls.get("name") or ref_dish_ls.get("dish_name") or "that dish"
                    )
                    if orig_spice <= 0:
                        msg_ls = (
                            f"{orig_name} already has spice level 0/5, which is the mildest "
                            "available — there isn't a strictly less spicy option. Your cart "
                            "was kept unchanged."
                        )
                        state = "CART_ACTIVE" if cart_items_ls else state
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg_ls,
                        )
                        await save_turn(msg_ls)
                        yield DoneEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            state=state,
                            total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                            tool_calls_count=tool_calls_ok + tool_calls_fail,
                        )
                        return
                    strict_max_spice = orig_spice - 1
                    constraints.pop("min_spice_level", None)
                    constraints["max_spice_level"] = strict_max_spice
                    explicit_replace_ls = bool(
                        re.search(
                            r"\b(?:replace|swap|switch|change)\b",
                            cleaned_message,
                            re.IGNORECASE,
                        )
                    )
                    if not explicit_replace_ls:
                        search_args_ls: dict[str, Any] = {
                            "open_only": True,
                            "max_spice_level": strict_max_spice,
                        }
                        if constraints.get("city"):
                            search_args_ls["city"] = constraints["city"]
                        if constraints.get("diet"):
                            search_args_ls["diet"] = constraints["diet"]
                        if constraints.get("exclude_allergens"):
                            search_args_ls["exclude_allergens"] = list(
                                constraints["exclude_allergens"]
                            )
                        if constraints.get("budget") is not None:
                            search_args_ls["budget"] = str(constraints["budget"])
                        if constraints.get("max_eta_minutes") is not None:
                            search_args_ls["max_eta_minutes"] = int(constraints["max_eta_minutes"])
                        search_args_ls = enforce_effective_constraints(
                            search_args_ls, constraints, is_search=True
                        )
                        sr_ls = await mcp.call_tool("search_restaurants", search_args_ls)
                        record_trace(mcp.traces[-1])
                        ls_raw = sr_ls.server_data if sr_ls.server_data is not None else sr_ls.data
                        ls_struct = _project_search_structured_data(ls_raw) if sr_ls.ok else None
                        ls_opts = (
                            build_llm_safe_search_view(ls_raw)["options"]
                            if (sr_ls.ok and ls_raw)
                            else []
                        )
                        ls_opts = [
                            o
                            for o in ls_opts
                            if o.get("spice_level") is not None
                            and int(o["spice_level"]) < orig_spice
                        ]
                        if not ls_opts:
                            msg_ls = (
                                f"No open dish strictly less spicy than {orig_name} "
                                f"(spice {orig_spice}/5, needing <= {strict_max_spice}/5) matched "
                                "all of your active constraints. Your cart was kept unchanged."
                            )
                            state = "CART_ACTIVE" if cart_items_ls else state
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=msg_ls,
                            )
                            await save_turn(msg_ls)
                            yield DoneEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                state=state,
                                total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                                tool_calls_count=tool_calls_ok + tool_calls_fail,
                            )
                            return
                        display_context = {
                            "options": ls_opts,
                            "city": (ls_raw or {}).get("city"),
                            "effective_budget": (ls_raw or {}).get("effective_budget"),
                        }
                        if ls_struct is not None:
                            ui_recommendations = [
                                rec
                                for rec in ui_recommendations
                                if rec.get("kind") != "search_results"
                            ]
                            ui_recommendations.append(ls_struct)
                            if len(ui_recommendations) > 4:
                                del ui_recommendations[:-4]
                            yield ToolCallResultEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=mcp.traces[-1].call_id,
                                tool_name="search_restaurants",
                                latency_ms=sr_ls.latency_ms,
                                sanitized_summary=mcp.traces[-1].sanitized_summary,
                                truncated=sr_ls.truncated,
                                structured_data=ls_struct,
                            )
                        msg_ls = (
                            "I kept your cart unchanged and found options strictly less spicy "
                            f"than {orig_name} (spice {orig_spice}/5, showing spice "
                            f"<= {strict_max_spice}/5)."
                        )
                        state = "AWAITING_SELECTION"
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg_ls,
                        )
                        await save_turn(
                            msg_ls,
                            {"options_count": len(ls_opts), "conversational_summary": msg_ls},
                        )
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
                    await save_turn(msg)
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
                    explicit_oid = _extract_explicit_order_id(cleaned_message)
                    short_ref = _extract_short_order_ref(cleaned_message)
                    orders_brief = (
                        None
                        if explicit_oid is not None
                        else await _fetch_user_orders_brief(self._store, user_id=user_id, limit=25)
                    )
                    all_active_brief = (
                        None
                        if explicit_oid is not None
                        else await _fetch_active_orders_brief(self._store, user_id=user_id)
                    )
                    short_matches = (
                        await _find_owned_short_ref(
                            self._store,
                            user_id=user_id,
                            prefix=short_ref[0],
                            suffix=short_ref[1],
                        )
                        if (explicit_oid is None and short_ref is not None)
                        else None
                    )
                    active_owned = (
                        await _check_owned_order(
                            self._store, user_id=user_id, order_id=active_order_id
                        )
                        if (explicit_oid is None and active_order_id is not None)
                        else None
                    )
                    ref_outcome, target_order_id, ref_msg, ref_cands = _resolve_order_reference(
                        message=cleaned_message,
                        active_order_id=active_order_id,
                        orders=orders_brief,
                        all_active_orders=all_active_brief,
                        active_order_owned=active_owned,
                        short_ref_matches=short_matches,
                        intent="track",
                    )
                    if ref_outcome == "none":
                        msg = ref_msg or "You don't have any orders yet."
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        await save_turn(msg)
                    elif ref_outcome == "clarify" or target_order_id is None:
                        clar = PendingClarification(
                            question=ref_msg
                            or (
                                "Which order would you like me to check? "
                                "Share the order reference or open My orders to pick one."
                            ),
                            reason="missing_selection",
                            candidate_ids=ref_cands,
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
                        await save_turn(clar.question)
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
                        tracked_struct: dict[str, Any] | None = None
                        if res.ok and res.data:
                            state = "TRACKING"
                            resolved_oid = str(res.data.get("order_id") or target_order_id)
                            with contextlib.suppress(ValueError):
                                active_order_id = UUID(resolved_oid)
                            rest_info = res.data.get("restaurant") or {}
                            rest_name = str(rest_info.get("name") or "Restaurant")
                            title = _upgrade_title_if_generic(
                                title,
                                restaurant_name=rest_name,
                                prefix="Order from",
                            )
                            tracked_struct = {
                                "tracked_order": {
                                    "order_id": resolved_oid,
                                    "status": str(res.data.get("status") or "PLACED"),
                                    "restaurant_name": rest_name,
                                    "can_cancel": bool(res.data.get("can_cancel", False)),
                                }
                            }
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
                            if re.search(
                                r"\bcan\s+i\s+(?:still\s+)?cancel\b",
                                cleaned_message,
                                re.I,
                            ):
                                st_label = _friendly_status_label(res.data.get("status"))
                                short_ref = _short_order_ref(resolved_oid)
                                msg = (
                                    f"Yes, you can still cancel your order from {rest_name} "
                                    f"(ref {short_ref}) while it is {st_label}."
                                    if res.data.get("can_cancel")
                                    else (
                                        f"No, your order from {rest_name} (ref {short_ref}) is "
                                        f"currently {st_label} and can no longer be cancelled."
                                    )
                                )
                        else:
                            msg = (
                                "I couldn't find that order in your account."
                                if res.error_code == "ORDER_NOT_FOUND"
                                else (res.error_message or "Could not track that order.")
                            )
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
                        await save_turn(msg, structured=tracked_struct)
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
                    explicit_oid = _extract_explicit_order_id(cleaned_message)
                    short_ref = _extract_short_order_ref(cleaned_message)
                    orders_brief = (
                        None
                        if explicit_oid is not None
                        else await _fetch_user_orders_brief(self._store, user_id=user_id, limit=25)
                    )
                    all_active_brief = (
                        None
                        if explicit_oid is not None
                        else await _fetch_active_orders_brief(self._store, user_id=user_id)
                    )
                    short_matches = (
                        await _find_owned_short_ref(
                            self._store,
                            user_id=user_id,
                            prefix=short_ref[0],
                            suffix=short_ref[1],
                        )
                        if (explicit_oid is None and short_ref is not None)
                        else None
                    )
                    active_owned = (
                        await _check_owned_order(
                            self._store, user_id=user_id, order_id=active_order_id
                        )
                        if (explicit_oid is None and active_order_id is not None)
                        else None
                    )
                    ref_outcome, target_order_id, ref_msg, ref_cands = _resolve_order_reference(
                        message=cleaned_message,
                        active_order_id=active_order_id,
                        orders=orders_brief,
                        all_active_orders=all_active_brief,
                        active_order_owned=active_owned,
                        short_ref_matches=short_matches,
                        intent="cancel",
                    )
                    if explicit_oid and (
                        await _check_owned_order(
                            self._store, user_id=user_id, order_id=explicit_oid
                        )
                        is False
                    ):
                        ref_outcome = "none"
                        ref_msg = "I couldn't find that order in your account."
                        yield ToolCallErrorEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_name="cancel_order",
                            tool_call_id="guard_" + uuid4().hex,
                            latency_ms=0,
                            error_code="ORDER_NOT_FOUND",
                            message=ref_msg,
                        )
                    if ref_outcome == "none":
                        msg = ref_msg or "You don't have any orders yet."
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        await save_turn(msg)
                    elif ref_outcome == "clarify" or target_order_id is None:
                        clar = PendingClarification(
                            question=ref_msg or "Which order would you like to cancel?",
                            reason="missing_selection",
                            candidate_ids=ref_cands,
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
                        await save_turn(clar.question)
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
                        await _gated_before_mutation()
                        res = await mcp.call_tool(
                            "cancel_order",
                            {"order_id": str(target_order_id), "reason": "Requested by user"},
                            tool_call_id=cid,
                        )
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        cancel_struct: dict[str, Any] | None = None
                        short_ref = _short_order_ref(target_order_id)
                        if res.ok and res.data:
                            ui_errors_by_tool.pop("cancel_order", None)
                            active_order_id = target_order_id
                            state = "IDLE"
                            rest_label = None
                            with contextlib.suppress(Exception):
                                briefs = await _fetch_user_orders_brief(
                                    self._store, user_id=user_id, limit=25
                                )
                                for brief in briefs or []:
                                    if str(brief.get("order_id")) == str(target_order_id):
                                        rest_label = str(brief.get("restaurant_name") or "")
                                        break
                            title = _upgrade_title_if_generic(
                                title,
                                restaurant_name=rest_label,
                                prefix="Order from",
                            )
                            where_part = f" from {rest_label}" if rest_label else ""
                            refund_note = str(res.data.get("refund_note") or "").strip()
                            msg = (
                                f"Your order{where_part} (ref {short_ref}) has been cancelled. "
                                f"{refund_note}"
                            ).strip()
                            cancel_struct = {
                                "cancelled_order": {
                                    "order_id": str(target_order_id),
                                    "status": "CANCELLED",
                                    "restaurant_name": rest_label or "Restaurant",
                                }
                            }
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
                            err_code = res.error_code or "CANCELLATION_NOT_ELIGIBLE"
                            err_msg = res.error_message or "Could not cancel this order."
                            safe_cancel_details = _scrub_error_details(res.error_details)
                            ui_errors_by_tool["cancel_order"] = {
                                "code": err_code,
                                "message": err_msg,
                                "tool_name": "cancel_order",
                                "details": safe_cancel_details,
                            }
                            # Only persist active_order_id when backend verified ownership.
                            if err_code in {"ALREADY_CANCELLED", "CANCELLATION_NOT_ELIGIBLE"}:
                                active_order_id = target_order_id
                            if err_code == "ALREADY_CANCELLED":
                                msg = (
                                    f"Order (ref {short_ref}) was already cancelled. "
                                    "No real payment was charged."
                                )
                            elif err_code == "ORDER_NOT_FOUND":
                                msg = "I couldn't find that order in your account."
                            elif err_code == "CANCELLATION_NOT_ELIGIBLE":
                                cur_status = _friendly_status_label(
                                    str((res.error_details or {}).get("status") or "")
                                )
                                msg = f"That order (ref {short_ref}) can no longer be cancelled" + (
                                    f" because it is already {cur_status}."
                                    if cur_status and cur_status != "in progress"
                                    else " because preparation has already begun."
                                )
                            else:
                                msg = f"Unable to cancel that order (ref {short_ref}). {err_msg}"
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=cid,
                                tool_name="cancel_order",
                                latency_ms=res.latency_ms,
                                error_code=err_code,
                                message=msg,
                                details=safe_cancel_details or None,
                            )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        await save_turn(msg, structured=cancel_struct)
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
                        await save_turn(question)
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
                        await _gated_before_mutation()
                        res = await mcp.call_tool("add_to_cart", mut_args, tool_call_id=cid)
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        full_payload = res.server_data if res.server_data is not None else res.data
                        if res.ok and full_payload and full_payload.get("cart"):
                            ui_errors_by_tool.pop("add_to_cart", None)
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
                            safe_qty_details = _scrub_error_details(res.error_details)
                            safe_qty_details["attempted_quantity"] = make_qty
                            if (
                                len(cart_items) == 1
                                and str(cart_items[0].get("dish_id")) == target_dish_id
                            ):
                                cur_item = cart_items[0]
                                if cur_item.get("name"):
                                    safe_qty_details.setdefault(
                                        "dish_name", _safe_str_or_none(cur_item.get("name"))
                                    )
                                if cur_item.get("unit_price") is not None:
                                    safe_qty_details.setdefault(
                                        "unit_price",
                                        _safe_str_or_none(cur_item.get("unit_price")),
                                    )
                                if cur_item.get("quantity") is not None:
                                    safe_qty_details.setdefault(
                                        "preserved_quantity", int(cur_item.get("quantity") or 0)
                                    )
                                if (cart_full or {}).get("total") is not None:
                                    safe_qty_details.setdefault(
                                        "preserved_total",
                                        _safe_str_or_none((cart_full or {}).get("total")),
                                    )
                                if (cart_full or {}).get("restaurant_name"):
                                    safe_qty_details.setdefault(
                                        "restaurant_name",
                                        _safe_str_or_none((cart_full or {}).get("restaurant_name")),
                                    )
                            if err_code == "BUDGET_EXCEEDED":
                                _attach_budget_language(safe_qty_details, constraints)
                            ui_errors_by_tool["add_to_cart"] = {
                                "code": err_code,
                                "message": err_msg,
                                "tool_name": "add_to_cart",
                                "details": safe_qty_details,
                            }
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
                                details=safe_qty_details or None,
                            )
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=msg,
                        )
                        await save_turn(msg)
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
                    cart_items = (
                        sorted(
                            (full_cart or {}).get("items") or [],
                            key=lambda i: str(i.get("dish_id") or ""),
                        )
                        if cart_res.ok
                        else []
                    )
                    target_item: dict[str, Any] | None = None
                    rm_kind, rm_val = parse_remove_target(cleaned_message)
                    if rm_kind == "dish_id" and isinstance(rm_val, str):
                        matches = [
                            i for i in cart_items if str(i.get("dish_id") or "").upper() == rm_val
                        ]
                        if len(matches) == 1:
                            target_item = matches[0]
                    elif rm_kind == "ordinal" and isinstance(rm_val, int):
                        if 0 <= rm_val < len(cart_items):
                            target_item = cart_items[rm_val]
                    elif rm_kind == "pronoun":
                        if len(cart_items) == 1:
                            target_item = cart_items[0]
                    elif isinstance(rm_val, str):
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
                        await save_turn(question)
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
                        await _gated_before_mutation()
                        res = await mcp.call_tool("add_to_cart", mut_args, tool_call_id=cid)
                        trace = mcp.traces[-1]
                        record_trace(trace)
                        full_payload = res.server_data if res.server_data is not None else res.data
                        if res.ok and full_payload and full_payload.get("cart"):
                            ui_errors_by_tool.pop("add_to_cart", None)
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
                        await save_turn(msg)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                # Step E: Ask directly on underspecified browse phrases (avoid random search dumps).
                prev_opts_pre = list((display_context or {}).get("options") or [])
                if is_vague_discovery_intent(
                    cleaned_message,
                    delta=delta,
                    has_prior_options=bool(prev_opts_pre),
                ):
                    question = (
                        "What kind of food are you craving — any preferred cuisine, dish, "
                        "spice level, or budget?"
                    )
                    clar = PendingClarification(question=question, reason="other")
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
                    await save_turn(question)
                    yield DoneEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        state=state,
                        total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                        tool_calls_count=tool_calls_ok + tool_calls_fail,
                    )
                    return

                search_turn_qty = (
                    delta.quantity
                    if (
                        delta.quantity is not None
                        and 1 <= delta.quantity <= 50
                        and len(re.findall(r"\bd\d{4}\b", cleaned_message, re.I)) <= 1
                    )
                    else None
                )

                alternative_search = (
                    previous_alternative_search
                    if snapshot.state == "AWAITING_CLARIFICATION"
                    and accepts_alternatives(cleaned_message)
                    else None
                )
                exact_dish = (
                    named_dish(cleaned_message, cuisine=delta.cuisine)
                    if alternative_search is None
                    else None
                )
                allergen_exclusions = sorted(
                    set(profile_allergens) | set(constraints.get("exclude_allergens") or ())
                )
                relevant_allergens = _conflicting_allergens_in_message(
                    cleaned_message, {"exclude_allergens": allergen_exclusions}
                )

                # Ambiguous typo / leading-preposition ordinal (e.g., "at the first one"):
                # clarify safely instead of guessing, mutating, or burning a model call.
                prev_opts_pre = list((display_context or {}).get("options") or [])
                if _is_ambiguous_ordinal_typo(cleaned_message):
                    resolved_pre, _ = (
                        resolve_option_reference(cleaned_message, prev_opts_pre)
                        if prev_opts_pre
                        else (None, [])
                    )
                    if resolved_pre is not None:
                        cand_ids = [str(resolved_pre["dish_id"])]
                        question = (
                            f"I wasn't sure what you'd like to do with "
                            f"{resolved_pre['dish_name']} from {resolved_pre['restaurant_name']} "
                            f"(₹{resolved_pre['estimated_total']}). "
                            "Would you like to add it to your cart or view its details?"
                        )
                        state = "AWAITING_SELECTION"
                    else:
                        cand_ids = [str(o["dish_id"]) for o in prev_opts_pre[:5]]
                        question = (
                            "I didn't catch which action you wanted for the first option. "
                            "Could you tell me the dish you'd like to search for, view, or add?"
                        )
                        state = "AWAITING_CLARIFICATION"
                    clar = PendingClarification(
                        question=question,
                        reason="missing_selection" if resolved_pre is None else "other",
                        candidate_ids=cand_ids,
                    )
                    pending_clarification = clar.model_dump(mode="json")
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
                    await save_turn(question)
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
                hold_unverified_search = bool(
                    exact_dish or alternative_search is not None or search_only and search_turn_qty
                )
                preview_only = perms.is_preview_request
                resolved_dish_id: str | None = None
                resolved_restaurant_id: str | None = None
                pending_clar_op = (
                    (snapshot.pending_clarification or {}).get("pending_operation")
                    if snapshot.state == "AWAITING_CLARIFICATION"
                    else None
                )
                validated_pending_op: dict[str, Any] | None = None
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
                        validated_pending_op = {
                            "mode": str(pending_clar_op.get("mode") or "set"),
                            "dish_id": picked,
                            "quantity": pending_clar_op.get("quantity"),
                        }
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
                applied_lines: set[str] = set()
                assistant_chunks: list[str] = []
                last_options: list[dict[str, Any]] | None = None
                last_search: dict[str, Any] | None = None
                last_search_args: dict[str, Any] | None = None
                retained_options = False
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
                        resolved_restaurant_id = (
                            str(resolved.get("restaurant_id") or "").upper() or None
                        )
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
                        await save_turn(question)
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
                            await anyio.to_thread.run_sync(
                                lambda: self._quota.acquire_request_slot(user_id=user_id)
                            )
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
                                    if not seen_factual_tool and not hold_unverified_search:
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

                    if not seen_factual_tool and not hold_unverified_search:
                        for safe_tail in pre_guard.flush():
                            assistant_chunks.append(safe_tail)
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=safe_tail,
                            )

                    if not step_calls:
                        if (
                            seen_factual_tool
                            and step_texts
                            and not (
                                last_options is not None
                                and (not last_options or relevant_allergens or retained_options)
                            )
                        ):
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
                            and (pre_guard.suppressed or hold_unverified_search)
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
                        if (
                            call.name not in exposed_names
                            or alternative_search is not None
                            and call.name != "search_restaurants"
                            or exact_dish
                            and call.name == "get_menu"
                            and not last_options
                        ):
                            err_msg = (
                                "Search for the requested dish before browsing menus."
                                if exact_dish and call.name == "get_menu"
                                else "Order placement requires explicit user approval via preview."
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
                        if call.name == "search_restaurants":
                            if exact_dish:
                                args["query"] = dish_words(exact_dish)
                                args["offset"] = 0
                            elif alternative_search is not None:
                                args = alternative_search.copy()
                        if call.name == "preview_order" and "delivery_address" in args:
                            proposed_addr = str(args.get("delivery_address") or "").strip()
                            explicit_addr = extract_explicit_delivery_address(cleaned_message)
                            if proposed_addr and (
                                explicit_addr is None
                                or " ".join(proposed_addr.lower().split())
                                != " ".join(explicit_addr.lower().split())
                            ):
                                # B-03: Block unsolicited model-proposed address overrides.
                                err_msg = (
                                    "Cannot override your delivery address without an explicit "
                                    "address instruction in your message."
                                )
                                yield ToolCallErrorEvent(
                                    conversation_id=snapshot.id,
                                    turn_id=turn_id,
                                    seq=next_seq(),
                                    tool_call_id=call.call_id,
                                    tool_name=call.name,
                                    latency_ms=0,
                                    error_code="ADDRESS_OVERRIDE_NOT_AUTHORIZED",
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
                            if not proposed_addr:
                                args.pop("delivery_address", None)
                        if call.name == "add_to_cart":
                            replacing = args.get("mode") == "replace"
                            if replacing:
                                current = await mcp.call_tool("view_cart", {})
                                record_trace(mcp.traces[-1])
                                last_cart_data = (
                                    (current.server_data or current.data) if current.ok else None
                                )
                            cart_rest_id = (
                                str(last_cart_data.get("restaurant_id") or "").upper()
                                if last_cart_data
                                else None
                            ) or None
                            cart_dish_ids = (
                                {
                                    str(i.get("dish_id") or "").upper()
                                    for i in (last_cart_data.get("items") or [])
                                    if i.get("dish_id")
                                }
                                if last_cart_data
                                else None
                            )
                            auth_ok, auth_err = authorize_cart_mutation_args(
                                user_text=cleaned_message,
                                args=args,
                                allow_constraint_change=perms.allow_constraint_change,
                                resolved_dish_id=resolved_dish_id,
                                resolved_restaurant_id=resolved_restaurant_id,
                                cart_restaurant_id=cart_rest_id,
                                cart_dish_ids=cart_dish_ids,
                                less_spicy_relative=delta.less_spicy_relative,
                                pending_operation=validated_pending_op,
                            )
                            denied_code = None
                            arg_did_norm = str(args.get("dish_id") or "").upper()
                            rep_did_norm = str(args.get("replace_dish_id") or "").upper()
                            if (
                                auth_ok
                                and exact_dish
                                and args.get("mode") in {"increment", "set", "replace"}
                                and not any(
                                    o.get("dish_id") == arg_did_norm
                                    and matches_dish(exact_dish, o.get("dish_name") or "")
                                    for o in (prev_opts if last_options is None else last_options)
                                )
                            ):
                                auth_ok = False
                                auth_err = "Verify the requested dish before modifying the cart."
                            if arg_did_norm and arg_did_norm in applied_lines:
                                auth_ok, auth_err = False, "This change was already applied."
                            if auth_ok and replacing:
                                old = next(
                                    (
                                        i
                                        for i in (last_cart_data or {}).get("items", [])
                                        if str(i.get("dish_id") or "").upper() == rep_did_norm
                                    ),
                                    None,
                                )
                                if not old or not cart_rest_id:
                                    auth_ok, auth_err = False, "Which cart item should I replace?"
                                else:
                                    rows: list[dict[str, Any]] = []
                                    menu_ok = False
                                    for page_idx in range(4):
                                        menu = await mcp.call_tool(
                                            "get_menu",
                                            {
                                                "restaurant_id": cart_rest_id,
                                                "limit": 25,
                                                "offset": page_idx * 25,
                                            },
                                        )
                                        record_trace(mcp.traces[-1])
                                        if not menu.ok:
                                            break
                                        menu_ok = True
                                        page_data = menu.server_data or menu.data or {}
                                        page_items = page_data.get("items") or []
                                        rows.extend(page_items)
                                        if (
                                            any(
                                                str(i.get("dish_id") or "").upper() == arg_did_norm
                                                for i in page_items
                                            )
                                            or not page_data.get("has_more")
                                            or not page_items
                                        ):
                                            break
                                    new = (
                                        next(
                                            (
                                                i
                                                for i in rows
                                                if str(i.get("dish_id") or "").upper()
                                                == arg_did_norm
                                            ),
                                            None,
                                        )
                                        if menu_ok
                                        else None
                                    )
                                    qty = args.get("quantity", old["quantity"])
                                    cap = (last_cart_data or {}).get("effective_budget")
                                    if not new or type(qty) is not int or qty < 1:
                                        auth_ok, auth_err = (
                                            False,
                                            "I couldn't verify this replacement.",
                                        )
                                    elif delta.less_spicy_relative and (
                                        old.get("spice_level") is None
                                        or new.get("spice_level") is None
                                        or int(new["spice_level"]) >= int(old["spice_level"])
                                    ):
                                        auth_ok, auth_err = (
                                            False,
                                            "The proposed dish is not less spicy. "
                                            "Your cart is unchanged.",
                                        )
                                    elif cap is not None and Decimal(
                                        str(new["price"])
                                    ) * qty > Decimal(str(cap)):
                                        auth_ok = False
                                        denied_code = "BUDGET_EXCEEDED"
                                        auth_err = "The proposed replacement exceeds your budget."
                                    elif qty != old["quantity"]:
                                        auth_ok, auth_err = (
                                            False,
                                            "Please set the new quantity separately.",
                                        )
                            if not auth_ok:
                                err_code = denied_code or (
                                    "CLEAR_NOT_AUTHORIZED"
                                    if args.get("mode") == "clear"
                                    else (
                                        "REFERENCE_MISMATCH"
                                        if resolved_dish_id is not None
                                        and str(args.get("dish_id") or "").upper()
                                        != resolved_dish_id
                                        else "CART_MUTATION_NOT_AUTHORIZED"
                                    )
                                )
                                err_msg = auth_err or "Cart mutation was not authorized."
                                yield ToolCallErrorEvent(
                                    conversation_id=snapshot.id,
                                    turn_id=turn_id,
                                    seq=next_seq(),
                                    tool_call_id="guard_" + call.call_id,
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
                                    is_menu=(call.name == "get_menu"),
                                    allow_constraint_change=perms.allow_constraint_change,
                                    user_budget=user_budget_override,
                                    turn_quantity=(
                                        search_turn_qty
                                        if call.name == "search_restaurants"
                                        else None
                                    ),
                                    turn_cuisine=(
                                        delta.cuisine if call.name == "search_restaurants" else None
                                    ),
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
                            await _gated_before_mutation()

                        res = await mcp.call_tool(call.name, args, tool_call_id=call.call_id)
                        trace = mcp.traces[-1]
                        record_trace(trace)

                        if not res.ok:
                            safe_tool_details = _scrub_error_details(res.error_details)
                            if res.error_code == "BUDGET_EXCEEDED":
                                _attach_budget_language(safe_tool_details, constraints)
                            if (
                                call.name == "add_to_cart"
                                and res.error_code == "BUDGET_EXCEEDED"
                                and last_cart_data
                            ):
                                attempted_raw = args.get("quantity")
                                if isinstance(attempted_raw, int):
                                    safe_tool_details.setdefault(
                                        "attempted_quantity", attempted_raw
                                    )
                                cur_items = list(last_cart_data.get("items") or [])
                                if len(cur_items) == 1:
                                    cur_item = cur_items[0]
                                    if cur_item.get("name"):
                                        safe_tool_details.setdefault(
                                            "dish_name", _safe_str_or_none(cur_item.get("name"))
                                        )
                                    if cur_item.get("unit_price") is not None:
                                        safe_tool_details.setdefault(
                                            "unit_price",
                                            _safe_str_or_none(cur_item.get("unit_price")),
                                        )
                                    if cur_item.get("quantity") is not None:
                                        safe_tool_details.setdefault(
                                            "preserved_quantity",
                                            int(cur_item.get("quantity") or 0),
                                        )
                                    if last_cart_data.get("total") is not None:
                                        safe_tool_details.setdefault(
                                            "preserved_total",
                                            _safe_str_or_none(last_cart_data.get("total")),
                                        )
                            ui_errors_by_tool[call.name] = {
                                "code": res.error_code or "TOOL_ERROR",
                                "message": res.error_message or "Tool execution failed.",
                                "tool_name": call.name,
                                "details": safe_tool_details,
                            }
                            yield ToolCallErrorEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                tool_call_id=call.call_id,
                                tool_name=call.name,
                                latency_ms=res.latency_ms,
                                error_code=res.error_code or "TOOL_ERROR",
                                message=res.error_message or "Tool execution failed.",
                                details=safe_tool_details or None,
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

                        # Clear any earlier error for this exact tool once a later call succeeds.
                        ui_errors_by_tool.pop(call.name, None)
                        raw_for_ui = res.server_data if res.server_data is not None else res.data
                        llm_data_for_tool = res.data
                        # H-04: Filter get_menu items by active max_eta_minutes before display/LLM.
                        active_max_eta = constraints.get("max_eta_minutes")
                        menu_eta_filtered_note: str | None = None
                        if (
                            call.name == "get_menu"
                            and active_max_eta is not None
                            and isinstance(raw_for_ui, dict)
                            and isinstance(raw_for_ui.get("items"), list)
                        ):
                            try:
                                max_eta_int = int(active_max_eta)
                            except (TypeError, ValueError):
                                max_eta_int = None
                            if max_eta_int is not None:
                                orig_items = list(raw_for_ui["items"])
                                kept_items = [
                                    item
                                    for item in orig_items
                                    if item.get("eta_minutes") is not None
                                    and int(item["eta_minutes"]) <= max_eta_int
                                ]
                                dropped_count = len(orig_items) - len(kept_items)
                                raw_for_ui = {
                                    **raw_for_ui,
                                    "items": kept_items,
                                    "total": len(kept_items),
                                }
                                if isinstance(llm_data_for_tool, dict):
                                    llm_data_for_tool = {
                                        **llm_data_for_tool,
                                        "items": kept_items,
                                        "total": len(kept_items),
                                    }
                                if dropped_count > 0:
                                    menu_eta_filtered_note = (
                                        f"Filtered out {dropped_count} menu item(s) exceeding "
                                        f"your {max_eta_int}-minute delivery deadline."
                                    )
                        structured_data: dict[str, Any] | None = None
                        search_view = None
                        if call.name == "search_restaurants" and isinstance(raw_for_ui, dict):
                            if exact_dish:
                                raw_for_ui = restrict_result(raw_for_ui, exact_dish)
                            search_view = build_llm_safe_search_view(raw_for_ui)
                            retained_options = (
                                not search_view["options"]
                                and bool(last_options)
                                and last_search is not None
                                and last_search_args is not None
                                and last_search.get("city") == raw_for_ui.get("city")
                                and last_search.get("effective_budget")
                                == raw_for_ui.get("effective_budget")
                                and search_scope(last_search_args) == search_scope(args)
                                and narrows_query(last_search_args.get("query"), args.get("query"))
                            )
                            if not retained_options:
                                structured_data = _project_search_structured_data(raw_for_ui)
                            if (
                                structured_data is not None
                                and isinstance(raw_for_ui, dict)
                                and raw_for_ui.get("note")
                                and "Browsing " in str(raw_for_ui.get("note"))
                            ):
                                structured_data["summary_text"] = str(raw_for_ui["note"])
                        elif call.name == "get_menu":
                            structured_data = _project_menu_structured_data(raw_for_ui)
                            if structured_data is not None and menu_eta_filtered_note:
                                base_sum = str(structured_data.get("summary_text") or "").strip()
                                structured_data["summary_text"] = (
                                    f"{base_sum} {menu_eta_filtered_note}".strip()
                                )
                        if structured_data is not None:
                            if search_view is not None:
                                ui_recommendations = [
                                    rec
                                    for rec in ui_recommendations
                                    if rec.get("kind") != "search_results"
                                ]
                            ui_recommendations.append(structured_data)
                            if len(ui_recommendations) > 4:
                                del ui_recommendations[:-4]
                        yield ToolCallResultEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            tool_call_id=call.call_id,
                            tool_name=call.name,
                            latency_ms=res.latency_ms,
                            sanitized_summary=trace.sanitized_summary,
                            truncated=res.truncated,
                            structured_data=structured_data,
                        )

                        # Handle tool-specific state updates & secret isolation.
                        if search_view is not None:
                            seen_factual_tool = True
                            if retained_options:
                                completed_cleanly = True
                                break
                            last_search = raw_for_ui
                            last_search_args = args.copy()
                            view = search_view
                            last_options = view["options"]
                            display_context = {
                                "options": last_options,
                                "city": view["city"],
                                "effective_budget": view["effective_budget"],
                            }
                            if last_options:
                                distinct_rests = {
                                    str(o.get("restaurant_name") or "").strip()
                                    for o in last_options
                                    if o.get("restaurant_name")
                                }
                                if len(distinct_rests) == 1:
                                    title = _upgrade_title_if_generic(
                                        title,
                                        restaurant_name=next(iter(distinct_rests)),
                                        dish_name=(
                                            str(last_options[0].get("dish_name") or "")
                                            if len(last_options) == 1
                                            else None
                                        ),
                                        prefix="Options at",
                                    )
                            state = (
                                "AWAITING_SELECTION" if last_options else "AWAITING_CLARIFICATION"
                            )
                            if exact_dish and not last_options:
                                display_context["alternative_search"] = {
                                    **{
                                        key: value
                                        for key, value in args.items()
                                        if key not in {"query", "offset", "limit"}
                                    },
                                    "budget": raw_for_ui.get("effective_budget"),
                                    "quantity": raw_for_ui.get("quantity"),
                                }
                                completed_cleanly = True
                                break
                            if (
                                not last_options
                                and search_turn_qty is not None
                                and search_turn_qty > 1
                                and raw_for_ui.get("effective_budget") is not None
                                and not raw_for_ui.get("total")
                            ):
                                completed_cleanly = True
                                break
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
                            applied_lines.add(str(args.get("dish_id") or "").upper())
                            seen_factual_tool = True
                            full_add = res.server_data if res.server_data is not None else res.data
                            snap = CartSnapshot.model_validate(full_add["cart"])
                            last_cart_data = full_add["cart"]
                            last_cart_version = snap.version
                            if snap.restaurant_name:
                                first_dish = snap.items[0].name if len(snap.items) == 1 else None
                                title = _upgrade_title_if_generic(
                                    title,
                                    restaurant_name=snap.restaurant_name,
                                    dish_name=first_dish,
                                    prefix="Order from",
                                )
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
                            preview_items = list(res.server_data.get("items") or [])
                            preview_dish = (
                                str(preview_items[0].get("dish_name") or "")
                                if len(preview_items) == 1
                                else None
                            )
                            title = _upgrade_title_if_generic(
                                title,
                                restaurant_name=ui_ref.restaurant_name,
                                dish_name=preview_dish,
                                prefix="Order from",
                            )
                            state = "AWAITING_CONFIRMATION"
                            raw_preview_ui = redact_sensitive_payload(
                                {
                                    k: v
                                    for k, v in res.server_data.items()
                                    if k not in {"confirmation_id", "extra_approval_token"}
                                }
                            )
                            eff_diet = _safe_str_or_none(constraints.get("diet"))
                            excl_raw = constraints.get("exclude_allergens")
                            excl_list = (
                                [str(a) for a in excl_raw if a]
                                if isinstance(excl_raw, list) and excl_raw
                                else None
                            )
                            preview_events, preview_text = ApprovalGate.build_preview_events(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq_fn=next_seq,
                                ui_ref=ui_ref,
                                safe_preview=raw_preview_ui
                                if isinstance(raw_preview_ui, dict)
                                else {},
                                effective_diet=eff_diet,
                                excluded_allergens=excl_list,
                            )
                            for pev in preview_events:
                                if isinstance(pev, OrderPreviewEvent):
                                    ui_order_preview = pev.model_dump(
                                        mode="json",
                                        exclude={
                                            "conversation_id",
                                            "turn_id",
                                            "seq",
                                            "timestamp",
                                            "type",
                                        },
                                    )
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
                                raw_for_ui
                                if call.name == "get_menu"
                                else (res.server_data if res.server_data is not None else res.data)
                            )
                            if call.name == "get_menu" and full_other:
                                seen_factual_tool = True
                                rest_menu = full_other.get("restaurant") or {}
                                if isinstance(rest_menu, dict) and rest_menu.get("name"):
                                    title = _upgrade_title_if_generic(
                                        title,
                                        restaurant_name=str(rest_menu["name"]),
                                        prefix="Menu ·",
                                    )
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
                                            (
                                                llm_data_for_tool
                                                if call.name == "get_menu"
                                                else res.data
                                            )
                                            or {},
                                            label=f"mcp_{call.name}",
                                        ),
                                    },
                                )
                            )

                    if terminate_for_preview or completed_cleanly:
                        break
                    messages.append(ProviderMessage(role="tool", tool_results=tuple(tool_results)))

                if not completed_cleanly:
                    raise AgentError(
                        code="TOOL_STEP_LIMIT_EXCEEDED",
                        message="Reached maximum tool steps for this turn. Please refine request.",
                        retryable=False,
                    )

                final_text = "".join(assistant_chunks).strip()
                conversational_summary: str | None = final_text or None
                # Append deterministic factual lines when search ran (guarantees exact IDs,
                # restaurant_rating vs dish_rating, and duplicate dish names — Issues B & C).
                if last_options is not None and (
                    not pending_approval or exact_dish and not last_options
                ):
                    alg_note = _allergen_filter_note(
                        relevant_allergens if last_options else allergen_exclusions,
                        profile_allergens,
                    )
                    if not last_options:
                        result = last_search or {}
                        if result.get("total") and not exact_dish:
                            empty_msg = "There are no results on this page. Try an earlier page."
                        else:
                            empty_msg = _format_empty_search_message(
                                constraints,
                                cuisine=(last_search_args or {}).get("cuisine"),
                                exact_dish=exact_dish,
                                quantity=result.get("quantity") or 1,
                                effective_budget=result.get("effective_budget"),
                                allergen_note=alg_note,
                            )
                        if budget_reset_note:
                            empty_msg = budget_reset_note + empty_msg
                        separator = "\n\n" if final_text else ""
                        yield TextDeltaEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=next_seq(),
                            text=separator + empty_msg,
                        )
                        final_text += separator + empty_msg
                        conversational_summary = empty_msg
                    else:
                        rec_summary = next(
                            (
                                str(r["summary_text"])
                                for r in reversed(ui_recommendations)
                                if r.get("kind") == "search_results" and r.get("summary_text")
                            ),
                            None,
                        )
                        if not conversational_summary or re.search(
                            r"\[(?:D\d{4}|R\d{3})\]|\b(?:D\d{4}|R\d{3})\b", conversational_summary
                        ):
                            conversational_summary = rec_summary
                        if retained_options:
                            conversational_summary = (
                                "The narrower search returned no matches. These earlier options "
                                "still match your active filters."
                            )
                        verification_note = (
                            budget_reset_note
                            + ((conversational_summary if retained_options else "") or "")
                            + alg_note
                        )
                        if budget_reset_note or alg_note:
                            conversational_summary = (
                                budget_reset_note + (conversational_summary or "") + alg_note
                            )
                        factual_block = render_options_deterministically(last_options)
                        if not final_text or verification_note:
                            prefix = f"{verification_note.strip()}\n\n" if verification_note else ""
                            block_with_prompt = (
                                ("\n\n" if final_text else "")
                                + prefix
                                + factual_block
                                + "\n\nWhich of these options would you like to add to your cart?"
                            )
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=block_with_prompt,
                            )
                            final_text += block_with_prompt
                        elif any(
                            str(o["dish_id"]) not in final_text
                            or str(o["restaurant_rating"]) not in final_text
                            for o in last_options[:10]
                        ):
                            suffix = "\n\nVerified options:\n" + factual_block
                            if "?" not in final_text:
                                suffix += (
                                    "\n\nWhich of these options would you like to add to your cart?"
                                )
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=suffix,
                            )
                            final_text += suffix
                        elif "?" not in final_text:
                            sel_prompt = (
                                "\n\nWhich of these options would you like to add to your cart?"
                            )
                            yield TextDeltaEvent(
                                conversation_id=snapshot.id,
                                turn_id=turn_id,
                                seq=next_seq(),
                                text=sel_prompt,
                            )
                            final_text += sel_prompt

                elif (
                    last_options is None
                    and last_cart_data is not None
                    and not final_text
                    and not pending_approval
                ):
                    final_text = _format_cart_summary(last_cart_data)
                    conversational_summary = final_text
                    yield TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=next_seq(),
                        text=final_text,
                    )

                final_structured: dict[str, Any] = {}
                if last_options is not None:
                    final_structured["options_count"] = len(last_options)
                if conversational_summary:
                    final_structured["conversational_summary"] = conversational_summary[:600]
                if ui_order_preview is not None:
                    final_structured["order_preview"] = ui_order_preview
                await save_turn(final_text, final_structured or None)
                yield DoneEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=next_seq(),
                    state=state,
                    total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                    tool_calls_count=tool_calls_ok + tool_calls_fail,
                )

        except (AgentError, McpAuthError, McpClientError, ProviderError) as exc:
            flush_unrecorded_traces()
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
                        active_mcp_clients.append(recon_mcp)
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
                    flush_unrecorded_traces()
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
            flush_unrecorded_traces()
            if not persisted:
                await anyio.to_thread.run_sync(
                    lambda: self._store.release_turn_lease_on_error(
                        user_id=user_id,
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        audit_entries=audit_entries,
                    )
                )
