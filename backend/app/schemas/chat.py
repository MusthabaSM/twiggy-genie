"""Strict Pydantic v2 request and UI-safe response schemas for the streaming chat API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent.contracts import ConversationState
from app.agent.state import ApprovalAction
from app.schemas.menu import DishId, RestaurantId
from app.schemas.orders import OrderSummary


class RecommendationAction(BaseModel):
    """A card is a single capability. No catalogue prose or arbitrary arguments."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["menu", "details", "alternatives", "add_one"]
    restaurant_id: RestaurantId
    dish_id: DishId | None = None

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if (self.operation == "menu") != (self.dish_id is None):
            raise ValueError("Only menu actions omit the dish ID.")
        return self

    def label(self) -> str:
        return f"[card {self.operation} {self.restaurant_id} {self.dish_id or ''}]"


class ChatStreamRequest(BaseModel):
    """POST /api/chat/stream payload. User identity and totals derive strictly server-side."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    conversation_id: UUID | None = Field(
        default=None,
        description="Existing conversation UUID to continue; omit to start a new conversation.",
    )
    message: str | None = Field(
        default=None,
        max_length=2000,
        description="Natural-language user turn text (max 2,000 characters).",
    )
    recommendation_action: RecommendationAction | None = None
    display_text: str | None = Field(
        default=None,
        max_length=500,
        description=(
            "Optional customer-facing user bubble label for structured UI button actions; "
            "never replaces authoritative message content used for tool execution."
        ),
    )
    approval_action: ApprovalAction | None = Field(
        default=None,
        description="Structured UI button action bound to a server-issued preview_ref UUID.",
    )
    client_request_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9_.:-]+$",
        description="Optional client correlation identifier for request tracing.",
    )

    @field_validator("message", "display_text", mode="before")
    @classmethod
    def _normalize_message(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def _require_message_or_action(self) -> Self:
        has_msg = bool(self.message)
        has_action = self.approval_action is not None
        if sum((has_msg, has_action, self.recommendation_action is not None)) != 1:
            raise ValueError("Provide exactly one message, approval or recommendation action.")
        if self.display_text is not None and has_action:
            raise ValueError("display_text is only valid when message is provided.")
        return self


class ChatSessionSummary(BaseModel):
    """Compact UI-safe conversation summary returned by GET /api/chat/sessions."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    title: str | None = None
    state: ConversationState
    active_order_id: UUID | None = None
    last_cart_version: int | None = None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None


class ChatSessionListResponse(BaseModel):
    """Paginated list of conversations owned by the authenticated user."""

    model_config = ConfigDict(extra="forbid")

    sessions: list[ChatSessionSummary]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
    has_more: bool


class ChatMessageItem(BaseModel):
    """Single sanitized chronological message for conversation restoration."""

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=0)
    role: Literal["user", "assistant", "system_notice"]
    content: str
    structured_payload: dict[str, Any] | None = None
    created_at: datetime


class ChatMessagePageResponse(BaseModel):
    """Paginated chronological message list for GET /api/chat/sessions/{id}/messages."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    messages: list[ChatMessageItem]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
    has_more: bool


class ChatSessionDetailResponse(BaseModel):
    """UI-safe conversation detail without audit logs, encrypted fields, or secrets."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    title: str | None = None
    state: ConversationState
    version: int = Field(ge=1)
    active_order_id: UUID | None = None
    last_cart_version: int | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    display_context: dict[str, Any] = Field(default_factory=dict)
    pending_clarification: dict[str, Any] | None = None
    pending_preview: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None
    messages: list[ChatMessageItem] = Field(default_factory=list)
    messages_total: int = Field(ge=0)
    messages_has_more: bool


class CheckoutStatusResponse(BaseModel):
    """Authoritative read-only correlation result for a checkout attempt."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["confirmed", "high_value_required", "not_placed", "uncertain"]
    correlation_source: Literal[
        "idempotency_event",
        "confirmation_digest",
        "idempotency_status",
        "none",
    ]
    conversation_id: UUID | None = None
    order: OrderSummary | None = None
    pending_preview: dict[str, Any] | None = None
    error_code: str | None = None
