"""Shared typed contracts for Genie agent state, MCP tools, approvals, and redaction."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.logging import sanitize_text
from app.schemas.auth import AllergenCode, DietType
from app.schemas.cart import CartSnapshot, OrderConstraints

ConversationState = Literal[
    "IDLE",
    "DISCOVERING",
    "AWAITING_CLARIFICATION",
    "AWAITING_SELECTION",
    "CART_ACTIVE",
    "AWAITING_CONFIRMATION",
    "AWAITING_EXTRA_APPROVAL",
    "ORDER_PLACED",
    "TRACKING",
]

MUTATING_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "add_to_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
)
NON_IDEMPOTENT_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "add_to_cart",
        "place_order",
        "cancel_order",
    }
)
ALL_MANDATORY_MCP_TOOLS: tuple[str, ...] = (
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
)
# place_order is intentionally withheld from the LLM tool list and invoked solely
# by the future deterministic ApprovalGate after explicit user consent.
LLM_EXPOSED_MCP_TOOLS: tuple[str, ...] = tuple(
    name for name in ALL_MANDATORY_MCP_TOOLS if name != "place_order"
)

_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "bearer",
        "confirmation_id",
        "extra_approval_token",
        "extra_approval_token_hash",
        "password",
        "password_hash",
        "secret",
        "token",
        "token_hash",
    }
)


def redact_sensitive_payload(value: Any) -> Any:
    """Recursively scrub credentials and confirmation secrets from trace/UI payloads."""
    if isinstance(value, dict):
        return {
            str(k): (
                "[REDACTED]"
                if str(k).strip().lower() in _SENSITIVE_KEYS
                else redact_sensitive_payload(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive_payload(item) for item in value]
    if isinstance(value, tuple):
        return [redact_sensitive_payload(item) for item in value]
    if isinstance(value, str):
        return sanitize_text(value)
    return value


def truncate_tool_payload(payload: dict[str, Any], max_chars: int) -> tuple[dict[str, Any], bool]:
    """Return a bounded JSON-safe dict representation without silently corrupting structure."""
    rendered = json.dumps(payload, default=str, ensure_ascii=True)
    if len(rendered) <= max_chars:
        return payload, False

    def _fits(candidate: dict[str, Any]) -> bool:
        return len(json.dumps(candidate, default=str, ensure_ascii=True)) <= max_chars

    compacted: dict[str, Any] = {"_truncated": True, "_original_chars": len(rendered)}
    dropped_keys: list[str] = []

    for key, val in payload.items():
        committed = False
        if isinstance(val, list):
            for limit in (5, 3, 2, 1):
                if len(val) < limit and limit != 5:
                    continue
                trial = dict(compacted)
                slice_len = min(len(val), limit)
                trial[key] = val[:slice_len]
                omitted = len(val) - slice_len
                if omitted > 0:
                    trial[f"{key}_omitted_count"] = omitted
                if dropped_keys:
                    trial["_dropped_keys"] = dropped_keys
                if _fits(trial):
                    compacted = trial
                    compacted.pop("_dropped_keys", None)
                    committed = True
                    break
        else:
            trial = dict(compacted)
            trial[key] = val
            if dropped_keys:
                trial["_dropped_keys"] = dropped_keys
            if _fits(trial):
                compacted = trial
                compacted.pop("_dropped_keys", None)
                committed = True
        if not committed:
            dropped_keys.append(key)

    if dropped_keys:
        compacted["_dropped_keys"] = dropped_keys
        while dropped_keys and not _fits(compacted):
            compacted["_dropped_keys"] = dropped_keys[:-1]
            if not compacted["_dropped_keys"]:
                compacted.pop("_dropped_keys", None)
                break
            dropped_keys.pop()
    return compacted, True


class ToolSchemaSpec(BaseModel):
    """Provider-independent representation of a tool discovered via MCP tools/list."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None
    read_only_hint: bool = False
    destructive_hint: bool = False
    idempotent_hint: bool = False


class ToolCallRequest(BaseModel):
    """Normalized request for an MCP tool call originating from the model or ApprovalGate."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Opaque provider-internal metadata (e.g., Gemini thought_signature). Never sent to UI/logs.
    provider_metadata: dict[str, Any] = Field(default_factory=dict, repr=False)


class ToolCallResponse(BaseModel):
    """Normalized result returned after invoking an MCP tool.

    ``data`` is always redacted and size-bounded (safe for LLM/UI forwarding).
    ``server_data`` holds the full unredacted, untruncated payload strictly for
    server-side vault/ApprovalGate extraction and is excluded from repr/model_dump.
    """

    model_config = ConfigDict(extra="forbid")

    call_id: str
    name: str
    ok: bool
    latency_ms: int
    data: dict[str, Any] | None = None
    server_data: dict[str, Any] | None = Field(default=None, repr=False, exclude=True)
    error_code: str | None = None
    error_message: str | None = None
    error_details: dict[str, Any] | None = None
    truncated: bool = False


class ToolExecutionTrace(BaseModel):
    """UI- and audit-safe record of one MCP tool invocation (secrets redacted)."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    tool_name: str
    ok: bool
    latency_ms: int
    sanitized_args: dict[str, Any] = Field(default_factory=dict)
    sanitized_summary: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    truncated: bool = False


class TokenUsage(BaseModel):
    """Honest token and optional cost metadata (unknown stays None / cost_known=False)."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model_id: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    cached_tokens: int | None = None
    tool_use_prompt_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: Decimal | None = None
    cost_known: bool = False


class TurnMetrics(BaseModel):
    """Aggregate per-turn observability snapshot for SSE usage events and M6 evaluation."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    turn_id: UUID
    model_latency_ms: int = 0
    tool_latency_ms: int = 0
    total_latency_ms: int = 0
    tool_calls_succeeded: int = 0
    tool_calls_failed: int = 0
    model_requests: int = 0
    usage: list[TokenUsage] = Field(default_factory=list)

    @property
    def tool_calls_total(self) -> int:
        return self.tool_calls_succeeded + self.tool_calls_failed


class ActiveConstraints(BaseModel):
    """Combined read-only view of profile and active order-specific constraints."""

    model_config = ConfigDict(extra="forbid")

    city: str
    diet: DietType
    profile_allergens: list[AllergenCode] = Field(default_factory=list)
    profile_budget: Decimal | None = None
    order_constraints: OrderConstraints = Field(default_factory=OrderConstraints)
    effective_budget: Decimal | None = None


class RestaurantRef(BaseModel):
    """Compact restaurant reference remembered in conversation display context."""

    model_config = ConfigDict(extra="forbid")

    restaurant_id: str
    name: str
    city: str
    is_open: bool
    eta_minutes: int | None = None


class DishRef(BaseModel):
    """Compact dish reference keyed strictly by original dish_id."""

    model_config = ConfigDict(extra="forbid")

    dish_id: str
    restaurant_id: str
    name: str
    price: Decimal
    spice_level: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str] = Field(default_factory=list)
    eta_minutes: int | None = None


class PendingClarification(BaseModel):
    """Single focused clarification awaiting the user's next turn."""

    model_config = ConfigDict(extra="forbid")

    question: str
    reason: Literal[
        "missing_selection",
        "ambiguous_dish_name",
        "cross_restaurant_conflict",
        "no_match",
        "delivery_address",
        "other",
    ]
    candidate_ids: list[str] = Field(default_factory=list)


class PendingPreviewRef(BaseModel):
    """UI-safe preview handle bound to an approval button (no raw secrets)."""

    model_config = ConfigDict(extra="forbid")

    preview_ref: UUID
    cart_version: int
    restaurant_id: str
    restaurant_name: str
    total: Decimal
    expires_at: datetime
    requires_extra_approval: bool
    stage: Literal["initial", "high_value"]
    threshold: Decimal = Decimal("2000.00")


class ServerPendingApprovalVault(BaseModel):
    """Server-side-only confirmation secret bundle — NEVER sent to LLM, UI, or logs."""

    model_config = ConfigDict(extra="forbid")

    preview_ref: UUID
    confirmation_id: str = Field(repr=False)
    extra_approval_token: str | None = Field(default=None, repr=False)
    cart_version: int
    total: Decimal
    requires_extra_approval: bool
    expires_at: datetime
    stage: Literal["initial", "high_value"]


class ApprovalGateDecision(BaseModel):
    """Deterministic server-side gate outcome before any place_order invocation."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "allow_place_order",
        "await_initial_approval",
        "await_extra_approval",
        "require_preview",
        "invalidate_preview",
        "deny",
    ]
    reason: str
    extra_approval_confirmed: bool = False
    # Explicitly records that model-generated tool args never satisfy human consent.
    source: Literal["ui_button", "explicit_user_turn", "server_policy"] = "server_policy"


class AgentTurnContext(BaseModel):
    """Serializable server-side turn context (designed for PostgreSQL persistence in 5B)."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    turn_id: UUID
    user_id: UUID
    user_message: str
    state: ConversationState = "IDLE"
    constraints: ActiveConstraints
    selected_restaurants: list[RestaurantRef] = Field(default_factory=list)
    selected_dishes: list[DishRef] = Field(default_factory=list)
    pending_clarification: PendingClarification | None = None
    pending_preview: PendingPreviewRef | None = None
    # Server-side secret vault excluded from UI projection via model_dump(exclude=...).
    pending_approval_vault: ServerPendingApprovalVault | None = Field(default=None, repr=False)
    active_order_id: UUID | None = None
    cart_snapshot: CartSnapshot | None = None
    tool_history: list[ToolExecutionTrace] = Field(default_factory=list)
    metrics: TurnMetrics

    def to_ui_safe_dict(self) -> dict[str, Any]:
        """Project only UI-safe fields, stripping server-only approval secrets."""
        return redact_sensitive_payload(
            self.model_dump(mode="json", exclude={"pending_approval_vault"})
        )
