"""Strict Pydantic v2 request and UI-safe response schemas for the streaming chat API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent.contracts import ConversationState
from app.agent.state import ApprovalAction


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

    @field_validator("message", mode="before")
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
        if has_msg == has_action:
            raise ValueError("Provide exactly one of non-empty message or approval_action.")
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
