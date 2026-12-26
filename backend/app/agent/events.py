"""Typed streaming event models for the future SSE chat API and React UI."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.agent.contracts import (
    ConversationState,
    PendingClarification,
    PendingPreviewRef,
    TokenUsage,
    redact_sensitive_payload,
)
from app.schemas.cart import CartSnapshot


def _utc_now() -> datetime:
    return datetime.now(UTC)


class BaseAgentEvent(BaseModel):
    """Common correlation envelope shared by every streaming agent event."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    turn_id: UUID
    seq: int = Field(ge=0)
    timestamp: datetime = Field(default_factory=_utc_now)

    def to_sse(self) -> str:
        """Render as a redacted Server-Sent Events frame."""
        safe_payload = redact_sensitive_payload(self.model_dump(mode="json"))
        event_name = safe_payload["type"]
        return f"id: {self.seq}\nevent: {event_name}\ndata: {json.dumps(safe_payload)}\n\n"


class MessageStartEvent(BaseAgentEvent):
    type: Literal["message_start"] = "message_start"
    state: ConversationState
    is_new_conversation: bool = False


class TextDeltaEvent(BaseAgentEvent):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolCallStartEvent(BaseAgentEvent):
    type: Literal["tool_call_start"] = "tool_call_start"
    tool_call_id: str
    tool_name: str
    sanitized_args: dict[str, Any] = Field(default_factory=dict)


class ToolCallResultEvent(BaseAgentEvent):
    type: Literal["tool_call_result"] = "tool_call_result"
    tool_call_id: str
    tool_name: str
    latency_ms: int
    sanitized_summary: dict[str, Any] = Field(default_factory=dict)
    truncated: bool = False
    structured_data: dict[str, Any] | None = None


class ToolCallErrorEvent(BaseAgentEvent):
    type: Literal["tool_call_error"] = "tool_call_error"
    tool_call_id: str
    tool_name: str
    latency_ms: int
    error_code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] | None = None


class CartUpdatedEvent(BaseAgentEvent):
    type: Literal["cart_updated"] = "cart_updated"
    cart: CartSnapshot


class ClarificationRequiredEvent(BaseAgentEvent):
    type: Literal["clarification_required"] = "clarification_required"
    clarification: PendingClarification


class OrderPreviewEvent(BaseAgentEvent):
    """UI-safe preview payload (excludes raw confirmation_id and extra_approval_token)."""

    type: Literal["order_preview"] = "order_preview"
    preview: PendingPreviewRef
    restaurant_id: str
    restaurant_name: str
    items: list[dict[str, Any]] = Field(default_factory=list)
    subtotal: Decimal
    delivery_fee: Decimal
    platform_fee: Decimal
    tax: Decimal
    total: Decimal
    delivery_address: str
    city: str | None = None
    uses_city_fallback: bool | None = None
    estimated_eta_minutes: int
    effective_budget: Decimal | None = None
    remaining_budget: Decimal | None = None
    effective_diet: str | None = None
    excluded_allergens: list[str] | None = None
    order_constraints: dict[str, Any] | None = None
    special_instructions: str | None = None
    approval_instructions: str


class ApprovalRequiredEvent(BaseAgentEvent):
    type: Literal["approval_required"] = "approval_required"
    preview_ref: UUID
    total: Decimal
    expires_at: datetime
    prompt: str


class ExtraApprovalRequiredEvent(BaseAgentEvent):
    type: Literal["extra_approval_required"] = "extra_approval_required"
    preview_ref: UUID
    total: Decimal
    threshold: Decimal = Decimal("2000.00")
    expires_at: datetime
    prompt: str


class OrderPlacedEvent(BaseAgentEvent):
    type: Literal["order_placed"] = "order_placed"
    order_id: UUID
    status: Literal["PLACED"] = "PLACED"
    restaurant_name: str
    total: Decimal
    estimated_eta_minutes: int
    delivery_address: str
    extra_approval_confirmed: bool
    placed_at: datetime


class UsageEvent(BaseAgentEvent):
    type: Literal["usage"] = "usage"
    usage: TokenUsage
    model_latency_ms: int
    tool_latency_ms: int
    tool_calls_succeeded: int
    tool_calls_failed: int


class ErrorEvent(BaseAgentEvent):
    type: Literal["error"] = "error"
    code: str
    message: str
    retryable: bool = False


class DoneEvent(BaseAgentEvent):
    type: Literal["done"] = "done"
    state: ConversationState
    total_latency_ms: int
    tool_calls_count: int


AgentEvent = Annotated[
    MessageStartEvent
    | TextDeltaEvent
    | ToolCallStartEvent
    | ToolCallResultEvent
    | ToolCallErrorEvent
    | CartUpdatedEvent
    | ClarificationRequiredEvent
    | OrderPreviewEvent
    | ApprovalRequiredEvent
    | ExtraApprovalRequiredEvent
    | OrderPlacedEvent
    | UsageEvent
    | ErrorEvent
    | DoneEvent,
    Field(discriminator="type"),
]
