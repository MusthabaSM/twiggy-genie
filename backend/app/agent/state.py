"""Pure agent state machine, persistence/vault/quota protocols, and binding helpers.

Zero SQLAlchemy, ORM, FastAPI, or commerce service imports belong here.
Concrete PostgreSQL/SQLite adapters live in backend/app/services/.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.agent.contracts import ConversationState, ToolExecutionTrace

ApprovalActionType = Literal["confirm_order", "confirm_high_value", "reject_preview"]
ApprovalStage = Literal["initial", "high_value"]
MessageRole = Literal["user", "assistant", "system_notice"]

ALLOWED_TRANSITIONS: dict[ConversationState, frozenset[ConversationState]] = {
    "IDLE": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "ORDER_PLACED",
            "TRACKING",
        }
    ),
    "DISCOVERING": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "TRACKING",
        }
    ),
    "AWAITING_CLARIFICATION": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "ORDER_PLACED",
            "TRACKING",
        }
    ),
    "AWAITING_SELECTION": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "TRACKING",
        }
    ),
    "CART_ACTIVE": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "TRACKING",
        }
    ),
    "AWAITING_CONFIRMATION": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "AWAITING_EXTRA_APPROVAL",
            "ORDER_PLACED",
            "TRACKING",
        }
    ),
    "AWAITING_EXTRA_APPROVAL": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "AWAITING_EXTRA_APPROVAL",
            "ORDER_PLACED",
            "TRACKING",
        }
    ),
    "ORDER_PLACED": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "ORDER_PLACED",
            "TRACKING",
        }
    ),
    "TRACKING": frozenset(
        {
            "IDLE",
            "DISCOVERING",
            "AWAITING_CLARIFICATION",
            "AWAITING_SELECTION",
            "CART_ACTIVE",
            "AWAITING_CONFIRMATION",
            "ORDER_PLACED",
            "TRACKING",
        }
    ),
}


def validate_state_transition(current: ConversationState, target: ConversationState) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise ValueError(f"Disallowed conversation transition: {current} -> {target}.")


def compute_constraints_hash(constraints: dict[str, Any] | None) -> str:
    """Compute a stable SHA-256 binding digest over normalized active constraints."""
    canonical = json.dumps(constraints or {}, sort_keys=True, default=str, ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_confirmation_correlation_digest(confirmation_id: str | UUID) -> str:
    """Irreversible SHA-256 digest correlating a checkout attempt to orders.confirmation_id."""
    raw = str(confirmation_id).strip()
    try:
        normalized = str(UUID(raw))
    except ValueError:
        normalized = raw
    return hashlib.sha256(f"twiggy-order-corr:{normalized}".encode()).hexdigest()


class ApprovalAction(BaseModel):
    """Structured UI button action bound to a non-secret preview_ref UUID."""

    model_config = ConfigDict(extra="forbid")

    type: ApprovalActionType
    preview_ref: UUID


class PendingApprovalRecord(BaseModel):
    """Encrypted approval bundle persisted on chat_sessions (ciphertext only)."""

    model_config = ConfigDict(extra="forbid")

    preview_ref: UUID
    confirmation_id_enc: str = Field(repr=False)
    extra_approval_token_enc: str | None = Field(default=None, repr=False)
    cart_version: int
    total: Decimal
    delivery_address: str
    restaurant_id: str
    requires_extra_approval: bool
    stage: ApprovalStage
    expires_at: datetime
    constraints_hash: str

    def to_ui_summary(self) -> dict[str, Any]:
        """Return UI-safe metadata excluding all encrypted or raw confirmation fields."""
        return {
            "preview_ref": str(self.preview_ref),
            "cart_version": self.cart_version,
            "total": str(self.total),
            "restaurant_id": self.restaurant_id,
            "delivery_address": self.delivery_address,
            "requires_extra_approval": self.requires_extra_approval,
            "stage": self.stage,
            "expires_at": self.expires_at.isoformat(),
        }


class StoredMessage(BaseModel):
    """Sanitized chat history entry loaded from or appended to chat_messages."""

    model_config = ConfigDict(extra="forbid")

    seq: int
    role: MessageRole
    content: str
    structured_payload: dict[str, Any] | None = None
    created_at: datetime | None = None


class ToolAuditEntry(BaseModel):
    """Sanitized audit log record written to tool_audit_logs."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    session_id: UUID | None
    turn_id: UUID | None
    source: Literal["genie", "mcp_external"] = "genie"
    tool_name: str
    ok: bool
    error_code: str | None = None
    latency_ms: int
    sanitized_args: dict[str, Any] = Field(default_factory=dict)
    sanitized_summary: dict[str, Any] = Field(default_factory=dict)
    model_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    @classmethod
    def from_trace(
        cls,
        trace: ToolExecutionTrace,
        *,
        user_id: UUID,
        session_id: UUID | None,
        turn_id: UUID | None,
    ) -> ToolAuditEntry:
        return cls(
            user_id=user_id,
            session_id=session_id,
            turn_id=turn_id,
            source="genie",
            tool_name=trace.tool_name,
            ok=trace.ok,
            error_code=trace.error_code,
            latency_ms=max(0, trace.latency_ms),
            sanitized_args=trace.sanitized_args,
            sanitized_summary=trace.sanitized_summary,
        )


@dataclass(slots=True)
class ConversationSnapshot:
    """Detached in-memory snapshot loaded by short DB transactions."""

    id: UUID
    user_id: UUID
    state: ConversationState
    version: int
    is_new: bool
    title: str | None = None
    active_order_id: UUID | None = None
    last_cart_version: int | None = None
    constraints: dict[str, Any] = field(default_factory=dict)
    display_context: dict[str, Any] = field(default_factory=dict)
    pending_clarification: dict[str, Any] | None = None
    pending_approval: PendingApprovalRecord | None = None
    expires_at: datetime | None = None
    history: list[StoredMessage] = field(default_factory=list)


@dataclass(slots=True)
class TurnSavePayload:
    """Validated updates committed atomically when releasing a turn lease."""

    user_id: UUID
    conversation_id: UUID
    turn_id: UUID
    expected_version: int
    state: ConversationState
    title: str | None
    active_order_id: UUID | None
    last_cart_version: int | None
    constraints: dict[str, Any]
    display_context: dict[str, Any]
    pending_clarification: dict[str, Any] | None
    pending_approval: PendingApprovalRecord | None
    new_messages: list[tuple[MessageRole, str, dict[str, Any] | None]]
    audit_entries: list[ToolAuditEntry]


@dataclass(slots=True)
class ApprovalBinding:
    """Expected binding context checked on every encrypted vault encrypt/decrypt."""

    user_id: UUID
    conversation_id: UUID
    preview_ref: UUID
    cart_version: int
    total: Decimal
    restaurant_id: str
    delivery_address: str
    constraints_hash: str
    expires_at: datetime


class ApprovalVaultProtocol(Protocol):
    def encrypt_secret(
        self,
        *,
        secret: str,
        kind: Literal["confirmation_id", "extra_approval_token"],
        binding: ApprovalBinding,
    ) -> str: ...

    def decrypt_secret(
        self,
        *,
        ciphertext: str,
        kind: Literal["confirmation_id", "extra_approval_token"],
        binding: ApprovalBinding,
    ) -> str: ...


class QuotaLimiterProtocol(Protocol):
    def acquire_request_slot(self, *, user_id: UUID) -> None: ...


class ConversationStoreProtocol(Protocol):
    def load_or_create_session(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID | None = None,
        max_history: int = 20,
        ttl_hours: int = 24,
    ) -> ConversationSnapshot: ...

    def acquire_turn_lease(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        lease_seconds: float,
        expected_version: int | None = None,
    ) -> int: ...

    def clear_pending_approval_on_edit(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
    ) -> None: ...

    def record_placed_order_atomic(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        order_id: UUID,
    ) -> None: ...

    def consume_pending_approval_atomic(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        preview_ref: UUID,
        expected_stage: ApprovalStage,
    ) -> PendingApprovalRecord: ...

    def save_and_release_turn(self, payload: TurnSavePayload) -> int: ...

    def release_turn_lease_on_error(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        audit_entries: list[ToolAuditEntry] | None = None,
    ) -> None: ...

    def list_sessions(self, *, user_id: UUID, limit: int = 25) -> list[dict[str, Any]]: ...

    def get_session_detail(self, *, user_id: UUID, conversation_id: UUID) -> dict[str, Any]: ...
