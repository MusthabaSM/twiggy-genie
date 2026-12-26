"""Short-transaction persistence store and shared DB quota limiter for Genie.

Guarantees:
- Lives outside backend/app/agent/ to preserve the strict zero-DB boundary inside app.agent.
- Every DB transaction commits and closes before any external LLM or MCP call begins.
- Enforces user ownership on every lookup/mutation (foreign == missing 404 SESSION_NOT_FOUND).
- Uses turn leases + optimistic version locking to prevent overlapping concurrent turn races.
- Atomically consumes pending approval slots before place_order to prevent double redemption.
- Uses llm_quota_buckets for multi-instance shared RPM/RPD caps without paid services.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import status
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.agent.contracts import redact_sensitive_payload
from app.agent.errors import AgentError, ProviderRateLimitError
from app.agent.state import (
    ApprovalStage,
    ConversationSnapshot,
    PendingApprovalRecord,
    StoredMessage,
    ToolAuditEntry,
    TurnSavePayload,
    compute_confirmation_correlation_digest,
)
from app.core.config import settings
from app.models import (
    ChatMessage,
    ChatRequestIdempotency,
    ChatSession,
    LlmQuotaBucket,
    Order,
    OrderItem,
    Restaurant,
    ToolAuditLog,
)

CHECKOUT_CORRELATION_MARKER_KEY = "__checkout_correlation__"
_CANCELLABLE_STATUSES = frozenset({"PLACED", "ACCEPTED"})
_TERMINAL_STATUSES = frozenset({"DELIVERED", "CANCELLED"})

IdempotencyOutcome = Literal["acquired", "replay", "conflict", "in_progress", "uncertain"]


@dataclass(slots=True)
class RequestClaimResult:
    """Result of atomically claiming a per-user client_request_id slot."""

    outcome: IdempotencyOutcome
    conversation_id: UUID | None = None
    attempt_token: UUID | None = None
    replay_events: list[dict[str, Any]] | None = None
    error_code: str | None = None


def compute_chat_request_hash(
    *,
    conversation_id: UUID | None,
    message: str | None,
    approval_action: dict[str, Any] | None,
    display_text: str | None = None,
) -> str:
    """Canonical SHA-256 fingerprint preventing conflicting reuse of client_request_id."""
    payload: dict[str, Any] = {
        "approval_action": approval_action,
        "conversation_id": str(conversation_id) if conversation_id is not None else None,
        "message": (message or "").strip() or None,
    }
    cleaned_display = (display_text or "").strip() or None
    if cleaned_display is not None:
        payload["display_text"] = cleaned_display
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _row_to_pending(row: ChatSession) -> PendingApprovalRecord | None:
    if (
        row.pending_stage is None
        or row.pending_preview_ref is None
        or row.pending_confirmation_id_enc is None
        or row.pending_expires_at is None
        or row.pending_total is None
    ):
        return None
    return PendingApprovalRecord(
        preview_ref=row.pending_preview_ref,
        confirmation_id_enc=row.pending_confirmation_id_enc,
        extra_approval_token_enc=row.pending_extra_approval_token_enc,
        cart_version=row.pending_cart_version or 1,
        total=row.pending_total,
        delivery_address=row.pending_delivery_address or "",
        restaurant_id=row.pending_restaurant_id or "",
        requires_extra_approval=bool(row.pending_requires_extra_approval),
        stage=row.pending_stage,  # type: ignore[arg-type]
        expires_at=_as_aware_utc(row.pending_expires_at) or _utc_now(),
        constraints_hash=row.pending_constraints_hash or "",
    )


def _db_now(db: Session) -> datetime:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        val = db.scalar(func.clock_timestamp())
        if isinstance(val, datetime):
            return _as_aware_utc(val) or _utc_now()
    return _utc_now()


class SqlAlchemyConversationStore:
    """PostgreSQL- and SQLite-compatible conversation persistence adapter."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    @contextmanager
    def _session(self):
        db = self._session_factory()
        try:
            yield db
        finally:
            db.close()

    def _lock_owned(self, db: Session, user_id: UUID, conversation_id: UUID) -> ChatSession:
        stmt = select(ChatSession).where(
            ChatSession.id == conversation_id,
            ChatSession.user_id == user_id,
        )
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        row = db.scalar(stmt)
        if row is None:
            raise AgentError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SESSION_NOT_FOUND",
                message="Conversation not found.",
            )
        return row

    def load_or_create_session(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID | None = None,
        max_history: int = 20,
        ttl_hours: int = 24,
    ) -> ConversationSnapshot:
        with self._session() as db, db.begin():
            now = _db_now(db)
            is_new = False
            if conversation_id is None:
                row = ChatSession(
                    id=uuid4(),
                    user_id=user_id,
                    state="IDLE",
                    version=1,
                    constraints_json={},
                    display_context_json={},
                    expires_at=now + timedelta(hours=ttl_hours),
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
                db.flush()
                is_new = True
            else:
                row = self._lock_owned(db, user_id, conversation_id)
                expires = _as_aware_utc(row.expires_at)
                if expires is not None and expires <= now:
                    raise AgentError(
                        status_code=status.HTTP_410_GONE,
                        code="SESSION_EXPIRED",
                        message="This conversation has expired. Start a new conversation.",
                    )

            msgs = list(
                db.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == row.id)
                    .order_by(ChatMessage.seq.desc())
                    .limit(max_history)
                )
            )
            msgs.reverse()
            history = [
                StoredMessage(
                    seq=m.seq,
                    role=m.role,  # type: ignore[arg-type]
                    content=m.content,
                    structured_payload=m.structured_payload,
                    created_at=_as_aware_utc(m.created_at),
                )
                for m in msgs
            ]
            return ConversationSnapshot(
                id=row.id,
                user_id=row.user_id,
                state=row.state,  # type: ignore[arg-type]
                version=row.version,
                is_new=is_new,
                title=row.title,
                active_order_id=row.active_order_id,
                last_cart_version=row.last_cart_version,
                constraints=dict(row.constraints_json or {}),
                display_context=dict(row.display_context_json or {}),
                pending_clarification=(
                    dict(row.pending_clarification_json) if row.pending_clarification_json else None
                ),
                pending_approval=_row_to_pending(row),
                expires_at=_as_aware_utc(row.expires_at),
                history=history,
            )

    def acquire_turn_lease(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        lease_seconds: float,
        expected_version: int | None = None,
    ) -> int:
        with self._session() as db, db.begin():
            row = self._lock_owned(db, user_id, conversation_id)
            now = _db_now(db)
            expires = _as_aware_utc(row.expires_at)
            if expires is not None and expires <= now:
                raise AgentError(
                    status_code=status.HTTP_410_GONE,
                    code="SESSION_EXPIRED",
                    message="This conversation has expired. Start a new conversation.",
                )
            if expected_version is not None and row.version != expected_version:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="TURN_CONFLICT",
                    message="Conversation changed concurrently; reload before continuing.",
                    retryable=True,
                )
            lease_exp = _as_aware_utc(row.turn_lease_expires_at)
            if row.active_turn_id is not None and lease_exp is not None and lease_exp > now:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="TURN_CONFLICT",
                    message="Another turn is still running on this conversation. Wait briefly.",
                    retryable=True,
                )
            # Atomic conditional UPDATE prevents concurrent SQLite legacy-tx double acquisition.
            conds = [
                ChatSession.id == conversation_id,
                ChatSession.user_id == user_id,
                ChatSession.version == row.version,
                or_(
                    ChatSession.active_turn_id.is_(None),
                    ChatSession.turn_lease_expires_at.is_(None),
                    ChatSession.turn_lease_expires_at <= now,
                ),
            ]
            new_version = row.version + 1
            upd = (
                update(ChatSession)
                .where(*conds)
                .values(
                    active_turn_id=turn_id,
                    turn_lease_expires_at=now + timedelta(seconds=lease_seconds),
                    version=new_version,
                    updated_at=now,
                )
            )
            if db.execute(upd, execution_options={"synchronize_session": False}).rowcount != 1:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="TURN_CONFLICT",
                    message="Another turn acquired this conversation concurrently. Retry shortly.",
                    retryable=True,
                )
            return new_version

    def clear_pending_approval_on_edit(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
    ) -> None:
        """Persist preview invalidation atomically before fallible LLM/MCP work."""
        with self._session() as db, db.begin():
            row = self._lock_owned(db, user_id, conversation_id)
            if row.active_turn_id != turn_id:
                return
            next_state = (
                ("CART_ACTIVE" if row.last_cart_version else "IDLE")
                if row.state in {"AWAITING_CONFIRMATION", "AWAITING_EXTRA_APPROVAL"}
                else row.state
            )
            upd = (
                update(ChatSession)
                .where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                    ChatSession.active_turn_id == turn_id,
                )
                .values(
                    state=next_state,
                    pending_preview_ref=None,
                    pending_confirmation_id_enc=None,
                    pending_extra_approval_token_enc=None,
                    pending_cart_version=None,
                    pending_total=None,
                    pending_delivery_address=None,
                    pending_restaurant_id=None,
                    pending_requires_extra_approval=False,
                    pending_stage=None,
                    pending_expires_at=None,
                    pending_constraints_hash=None,
                    updated_at=_db_now(db),
                )
            )
            db.execute(upd, execution_options={"synchronize_session": False})

    def record_placed_order_atomic(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        order_id: UUID,
    ) -> None:
        """Persist confirmed order_id atomically right after place_order succeeds."""
        with self._session() as db, db.begin():
            upd = (
                update(ChatSession)
                .where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                    ChatSession.active_turn_id == turn_id,
                )
                .values(
                    active_order_id=order_id,
                    state="ORDER_PLACED",
                    pending_preview_ref=None,
                    pending_confirmation_id_enc=None,
                    pending_extra_approval_token_enc=None,
                    pending_cart_version=None,
                    pending_total=None,
                    pending_delivery_address=None,
                    pending_restaurant_id=None,
                    pending_requires_extra_approval=False,
                    pending_stage=None,
                    pending_expires_at=None,
                    pending_constraints_hash=None,
                    updated_at=_db_now(db),
                )
            )
            db.execute(upd, execution_options={"synchronize_session": False})

    def consume_pending_approval_atomic(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        preview_ref: UUID,
        expected_stage: ApprovalStage,
    ) -> PendingApprovalRecord:
        """Atomically read and clear pending approval secrets so replay/race is impossible."""
        expired = False
        result: PendingApprovalRecord | None = None
        with self._session() as db, db.begin():
            row = self._lock_owned(db, user_id, conversation_id)
            if row.active_turn_id != turn_id:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="TURN_CONFLICT",
                    message="Conversation turn lease is no longer active.",
                )
            pending = _row_to_pending(row)
            if pending is None:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="APPROVAL_MISSING",
                    message="No pending order preview is awaiting approval.",
                )
            now = _db_now(db)
            if pending.expires_at <= now:
                # Commit cleanup before raising APPROVAL_EXPIRED outside transaction.
                self._clear_pending_fields(row)
                row.state = "CART_ACTIVE"
                row.updated_at = now
                db.flush()
                expired = True
            elif pending.preview_ref != preview_ref or pending.stage != expected_stage:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="APPROVAL_MISMATCH",
                    message="Approval does not match the active order preview or stage.",
                )
            else:
                # Atomic conditional UPDATE ensures single-use consumption even on SQLite
                # AND exits AWAITING_* state immediately so mid-flight cancellation cannot strand
                # the session waiting on a consumed secret.
                next_state = (
                    ("CART_ACTIVE" if row.last_cart_version else "IDLE")
                    if row.state in {"AWAITING_CONFIRMATION", "AWAITING_EXTRA_APPROVAL"}
                    else row.state
                )
                upd = (
                    update(ChatSession)
                    .where(
                        ChatSession.id == conversation_id,
                        ChatSession.user_id == user_id,
                        ChatSession.active_turn_id == turn_id,
                        ChatSession.pending_preview_ref == preview_ref,
                        ChatSession.pending_stage == expected_stage,
                    )
                    .values(
                        state=next_state,
                        pending_preview_ref=None,
                        pending_confirmation_id_enc=None,
                        pending_extra_approval_token_enc=None,
                        pending_cart_version=None,
                        pending_total=None,
                        pending_delivery_address=None,
                        pending_restaurant_id=None,
                        pending_requires_extra_approval=False,
                        pending_stage=None,
                        pending_expires_at=None,
                        pending_constraints_hash=None,
                        updated_at=now,
                    )
                )
                if db.execute(upd, execution_options={"synchronize_session": False}).rowcount != 1:
                    raise AgentError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="APPROVAL_MISMATCH",
                        message="Approval slot changed concurrently; request a fresh preview.",
                    )
                result = pending
        if expired or result is None:
            raise AgentError(
                status_code=status.HTTP_409_CONFLICT,
                code="APPROVAL_EXPIRED",
                message="Order preview expired. Request a fresh preview before approving.",
            )
        return result

    @staticmethod
    def _clear_pending_fields(row: ChatSession) -> None:
        row.pending_preview_ref = None
        row.pending_confirmation_id_enc = None
        row.pending_extra_approval_token_enc = None
        row.pending_cart_version = None
        row.pending_total = None
        row.pending_delivery_address = None
        row.pending_restaurant_id = None
        row.pending_requires_extra_approval = False
        row.pending_stage = None
        row.pending_expires_at = None
        row.pending_constraints_hash = None

    def save_and_release_turn(self, payload: TurnSavePayload) -> int:
        with self._session() as db, db.begin():
            row = self._lock_owned(db, payload.user_id, payload.conversation_id)
            now = _db_now(db)
            lease_exp = _as_aware_utc(row.turn_lease_expires_at)
            if (
                row.active_turn_id != payload.turn_id
                or row.version != payload.expected_version
                or lease_exp is None
                or lease_exp <= now
            ):
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="TURN_CONFLICT",
                    message=(
                        "Conversation lease expired or changed concurrently; reload to continue."
                    ),
                )
            values: dict[str, Any] = {
                "state": payload.state,
                "active_order_id": payload.active_order_id,
                "last_cart_version": payload.last_cart_version,
                "constraints_json": redact_sensitive_payload(payload.constraints),
                "display_context_json": redact_sensitive_payload(payload.display_context),
                "pending_clarification_json": (
                    redact_sensitive_payload(payload.pending_clarification)
                    if payload.pending_clarification
                    else None
                ),
                "active_turn_id": None,
                "turn_lease_expires_at": None,
                "version": payload.expected_version + 1,
                "updated_at": now,
                "expires_at": now + timedelta(hours=settings.agent_session_ttl_hours),
            }
            if payload.title:
                values["title"] = payload.title[:120]
            if payload.pending_approval is None:
                values.update(
                    pending_preview_ref=None,
                    pending_confirmation_id_enc=None,
                    pending_extra_approval_token_enc=None,
                    pending_cart_version=None,
                    pending_total=None,
                    pending_delivery_address=None,
                    pending_restaurant_id=None,
                    pending_requires_extra_approval=False,
                    pending_stage=None,
                    pending_expires_at=None,
                    pending_constraints_hash=None,
                )
            else:
                p = payload.pending_approval
                values.update(
                    pending_preview_ref=p.preview_ref,
                    pending_confirmation_id_enc=p.confirmation_id_enc,
                    pending_extra_approval_token_enc=p.extra_approval_token_enc,
                    pending_cart_version=p.cart_version,
                    pending_total=p.total,
                    pending_delivery_address=p.delivery_address,
                    pending_restaurant_id=p.restaurant_id,
                    pending_requires_extra_approval=p.requires_extra_approval,
                    pending_stage=p.stage,
                    pending_expires_at=p.expires_at,
                    pending_constraints_hash=p.constraints_hash,
                )
            upd = (
                update(ChatSession)
                .where(
                    ChatSession.id == payload.conversation_id,
                    ChatSession.user_id == payload.user_id,
                    ChatSession.active_turn_id == payload.turn_id,
                    ChatSession.version == payload.expected_version,
                    ChatSession.turn_lease_expires_at > now,
                )
                .values(**values)
            )
            if db.execute(upd, execution_options={"synchronize_session": False}).rowcount != 1:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="TURN_CONFLICT",
                    message=(
                        "Conversation lease expired or changed concurrently; reload to continue."
                    ),
                )
            new_version = payload.expected_version + 1

            last_seq = db.scalar(
                select(func.max(ChatMessage.seq)).where(ChatMessage.session_id == row.id)
            )
            next_seq = 0 if last_seq is None else int(last_seq) + 1
            for role, content, extra in payload.new_messages:
                safe_extra = redact_sensitive_payload(extra) if extra is not None else None
                db.add(
                    ChatMessage(
                        id=uuid4(),
                        session_id=row.id,
                        seq=next_seq,
                        role=role,
                        content=str(redact_sensitive_payload(content)),
                        structured_payload=safe_extra,
                        created_at=now,
                    )
                )
                next_seq += 1

            for entry in payload.audit_entries:
                db.add(
                    ToolAuditLog(
                        id=uuid4(),
                        user_id=entry.user_id,
                        session_id=entry.session_id,
                        turn_id=entry.turn_id,
                        source=entry.source,
                        tool_name=entry.tool_name[:64],
                        ok=entry.ok,
                        error_code=entry.error_code[:64] if entry.error_code else None,
                        latency_ms=max(0, entry.latency_ms),
                        sanitized_args=redact_sensitive_payload(entry.sanitized_args),
                        sanitized_summary=redact_sensitive_payload(entry.sanitized_summary),
                        model_id=entry.model_id[:80] if entry.model_id else None,
                        input_tokens=entry.input_tokens,
                        output_tokens=entry.output_tokens,
                        total_tokens=entry.total_tokens,
                        created_at=now,
                    )
                )
            db.flush()
            return new_version

    def release_turn_lease_on_error(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        audit_entries: list[ToolAuditEntry] | None = None,
    ) -> None:
        with self._session() as db, db.begin():
            now = _db_now(db)
            upd = (
                update(ChatSession)
                .where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                    ChatSession.active_turn_id == turn_id,
                )
                .values(
                    active_turn_id=None,
                    turn_lease_expires_at=None,
                    version=ChatSession.version + 1,
                    updated_at=now,
                )
            )
            if db.execute(upd, execution_options={"synchronize_session": False}).rowcount != 1:
                return
            for entry in audit_entries or []:
                db.add(
                    ToolAuditLog(
                        id=uuid4(),
                        user_id=entry.user_id,
                        session_id=entry.session_id,
                        turn_id=entry.turn_id,
                        source=entry.source,
                        tool_name=entry.tool_name[:64],
                        ok=entry.ok,
                        error_code=entry.error_code[:64] if entry.error_code else None,
                        latency_ms=max(0, entry.latency_ms),
                        sanitized_args=redact_sensitive_payload(entry.sanitized_args),
                        sanitized_summary=redact_sensitive_payload(entry.sanitized_summary),
                        model_id=entry.model_id[:80] if entry.model_id else None,
                        input_tokens=entry.input_tokens,
                        output_tokens=entry.output_tokens,
                        total_tokens=entry.total_tokens,
                        created_at=now,
                    )
                )
            db.flush()

    def list_sessions(self, *, user_id: UUID, limit: int = 25) -> list[dict[str, Any]]:
        with self._session() as db:
            rows = list(
                db.scalars(
                    select(ChatSession)
                    .where(ChatSession.user_id == user_id)
                    .order_by(ChatSession.updated_at.desc())
                    .limit(limit)
                )
            )
            return [
                {
                    "conversation_id": str(r.id),
                    "title": r.title,
                    "state": r.state,
                    "active_order_id": str(r.active_order_id) if r.active_order_id else None,
                    "updated_at": (_as_aware_utc(r.updated_at) or _utc_now()).isoformat(),
                    "expires_at": (
                        _as_aware_utc(r.expires_at).isoformat() if r.expires_at else None
                    ),
                }
                for r in rows
            ]

    def list_user_orders_brief(self, *, user_id: UUID, limit: int = 25) -> list[dict[str, Any]]:
        """Read-only latest-first summaries of orders owned strictly by user_id."""
        from app.services.orders import compute_simulated_status

        with self._session() as db:
            orders = list(
                db.scalars(
                    select(Order)
                    .where(Order.user_id == user_id)
                    .order_by(Order.created_at.desc(), Order.id.desc())
                    .limit(limit)
                )
            )
            if not orders:
                return []
            now = _db_now(db)
            restaurant_ids = {o.restaurant_id for o in orders}
            restaurants = {
                r.id: r.name
                for r in db.scalars(
                    select(Restaurant).where(Restaurant.id.in_(restaurant_ids))
                ).all()
            }
            order_ids = [o.id for o in orders]
            items_by_order: dict[UUID, list[str]] = {}
            for item in db.scalars(
                select(OrderItem)
                .where(OrderItem.order_id.in_(order_ids))
                .order_by(OrderItem.order_id, OrderItem.dish_id)
            ).all():
                items_by_order.setdefault(item.order_id, []).append(
                    f"{item.dish_name} × {item.quantity}"
                )

            results: list[dict[str, Any]] = []
            for o in orders:
                placed_utc = _as_aware_utc(o.created_at) or now
                effective_status = compute_simulated_status(placed_utc, now, o.status)
                lines = items_by_order.get(o.id, [])
                if len(lines) > 2:
                    summary = f"{', '.join(lines[:2])} +{len(lines) - 2} more"
                else:
                    summary = ", ".join(lines)
                results.append(
                    {
                        "order_id": str(o.id),
                        "status": effective_status,
                        "is_terminal": effective_status in _TERMINAL_STATUSES,
                        "can_cancel": effective_status in _CANCELLABLE_STATUSES,
                        "restaurant_name": restaurants.get(o.restaurant_id, "Restaurant"),
                        "items_summary": summary,
                        "total": f"{Decimal(o.total):.2f}",
                        "placed_at": placed_utc.isoformat(),
                    }
                )
            return results

    def list_active_orders_brief(self, *, user_id: UUID) -> list[dict[str, Any]]:
        """Read-only latest-first summaries of ALL non-terminal orders owned by user_id."""
        from app.services.orders import compute_simulated_status

        with self._session() as db:
            orders = list(
                db.scalars(
                    select(Order)
                    .where(Order.user_id == user_id, Order.status.notin_(_TERMINAL_STATUSES))
                    .order_by(Order.created_at.desc(), Order.id.desc())
                )
            )
            if not orders:
                return []
            now = _db_now(db)
            restaurant_ids = {o.restaurant_id for o in orders}
            restaurants = {
                r.id: r.name
                for r in db.scalars(
                    select(Restaurant).where(Restaurant.id.in_(restaurant_ids))
                ).all()
            }
            order_ids = [o.id for o in orders]
            items_by_order: dict[UUID, list[str]] = {}
            for item in db.scalars(
                select(OrderItem)
                .where(OrderItem.order_id.in_(order_ids))
                .order_by(OrderItem.order_id, OrderItem.dish_id)
            ).all():
                items_by_order.setdefault(item.order_id, []).append(
                    f"{item.dish_name} × {item.quantity}"
                )

            results: list[dict[str, Any]] = []
            for o in orders:
                placed_utc = _as_aware_utc(o.created_at) or now
                effective_status = compute_simulated_status(placed_utc, now, o.status)
                if effective_status in _TERMINAL_STATUSES:
                    continue
                lines = items_by_order.get(o.id, [])
                if len(lines) > 2:
                    summary = f"{', '.join(lines[:2])} +{len(lines) - 2} more"
                else:
                    summary = ", ".join(lines)
                results.append(
                    {
                        "order_id": str(o.id),
                        "status": effective_status,
                        "is_terminal": False,
                        "can_cancel": effective_status in _CANCELLABLE_STATUSES,
                        "restaurant_name": restaurants.get(o.restaurant_id, "Restaurant"),
                        "items_summary": summary,
                        "total": f"{Decimal(o.total):.2f}",
                        "placed_at": placed_utc.isoformat(),
                    }
                )
            return results

    def has_owned_order(self, *, user_id: UUID, order_id: UUID) -> bool:
        """Verify ownership of a specific order ID independent of recent-list pagination."""
        with self._session() as db:
            found = db.scalar(
                select(Order.id).where(Order.id == order_id, Order.user_id == user_id)
            )
            return found is not None

    def find_owned_orders_by_short_ref(
        self, *, user_id: UUID, prefix: str, suffix: str
    ) -> list[dict[str, Any]]:
        """Match a shortened order ref (8…4) across ALL orders owned by user_id."""
        from app.services.orders import compute_simulated_status

        clean_prefix = prefix.lower()
        clean_suffix = suffix.lower()
        with self._session() as db:
            rows = list(
                db.execute(
                    select(Order.id, Order.status, Order.created_at, Order.total, Restaurant.name)
                    .join(Restaurant, Order.restaurant_id == Restaurant.id)
                    .where(Order.user_id == user_id)
                    .order_by(Order.created_at.desc(), Order.id.desc())
                ).all()
            )
            now = _db_now(db)
            matched: list[dict[str, Any]] = []
            for oid, st, created_at, total, rest_name in rows:
                s = str(oid).lower()
                if s.startswith(clean_prefix) and s.endswith(clean_suffix):
                    placed_utc = _as_aware_utc(created_at) or now
                    eff = compute_simulated_status(placed_utc, now, st)
                    matched.append(
                        {
                            "order_id": str(oid),
                            "status": eff,
                            "is_terminal": eff in _TERMINAL_STATUSES,
                            "can_cancel": eff in _CANCELLABLE_STATUSES,
                            "restaurant_name": rest_name,
                            "items_summary": "",
                            "total": f"{Decimal(total):.2f}",
                            "placed_at": placed_utc.isoformat(),
                        }
                    )
            return matched

    def _clear_expired_pending_on_read(
        self, db: Session, row: ChatSession
    ) -> PendingApprovalRecord | None:
        """Hide and clear expired pending approval on reload without clobbering active turns."""
        pending = _row_to_pending(row)
        if pending is None:
            return None
        now = _db_now(db)
        if pending.expires_at > now:
            return pending
        lease_exp = _as_aware_utc(row.turn_lease_expires_at)
        has_live_lease = (
            row.active_turn_id is not None and lease_exp is not None and lease_exp > now
        )
        if not has_live_lease:
            next_state = (
                ("CART_ACTIVE" if row.last_cart_version else "IDLE")
                if row.state in {"AWAITING_CONFIRMATION", "AWAITING_EXTRA_APPROVAL"}
                else row.state
            )
            upd = (
                update(ChatSession)
                .where(
                    ChatSession.id == row.id,
                    ChatSession.user_id == row.user_id,
                    ChatSession.pending_preview_ref == pending.preview_ref,
                    or_(
                        ChatSession.active_turn_id.is_(None),
                        ChatSession.turn_lease_expires_at.is_(None),
                        ChatSession.turn_lease_expires_at <= now,
                    ),
                )
                .values(
                    state=next_state,
                    pending_preview_ref=None,
                    pending_confirmation_id_enc=None,
                    pending_extra_approval_token_enc=None,
                    pending_cart_version=None,
                    pending_total=None,
                    pending_delivery_address=None,
                    pending_restaurant_id=None,
                    pending_requires_extra_approval=False,
                    pending_stage=None,
                    pending_expires_at=None,
                    pending_constraints_hash=None,
                    updated_at=now,
                )
            )
            if db.execute(upd, execution_options={"synchronize_session": False}).rowcount == 1:
                row.state = next_state
                self._clear_pending_fields(row)
        return None

    def get_session_detail(self, *, user_id: UUID, conversation_id: UUID) -> dict[str, Any]:
        with self._session() as db, db.begin():
            row = db.scalar(
                select(ChatSession).where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                )
            )
            if row is None:
                raise AgentError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="SESSION_NOT_FOUND",
                    message="Conversation not found.",
                )
            pending = self._clear_expired_pending_on_read(db, row)
            msgs = list(
                db.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == row.id)
                    .order_by(ChatMessage.seq.asc())
                )
            )
            audits = list(
                db.scalars(
                    select(ToolAuditLog)
                    .where(ToolAuditLog.session_id == row.id)
                    .order_by(ToolAuditLog.created_at.asc())
                )
            )
            return {
                "conversation_id": str(row.id),
                "title": row.title,
                "state": row.state,
                "version": row.version,
                "active_order_id": str(row.active_order_id) if row.active_order_id else None,
                "last_cart_version": row.last_cart_version,
                "constraints": redact_sensitive_payload(row.constraints_json or {}),
                "display_context": redact_sensitive_payload(row.display_context_json or {}),
                "pending_clarification": redact_sensitive_payload(
                    row.pending_clarification_json or {}
                )
                if row.pending_clarification_json
                else None,
                "pending_preview": pending.to_ui_summary() if pending else None,
                "messages": [
                    {
                        "seq": m.seq,
                        "role": m.role,
                        "content": m.content,
                        "structured_payload": redact_sensitive_payload(m.structured_payload)
                        if m.structured_payload
                        else None,
                        "created_at": (_as_aware_utc(m.created_at) or _utc_now()).isoformat(),
                    }
                    for m in msgs
                ],
                "tool_audit": [
                    {
                        "tool_name": a.tool_name,
                        "ok": a.ok,
                        "error_code": a.error_code,
                        "latency_ms": a.latency_ms,
                        "sanitized_args": redact_sensitive_payload(a.sanitized_args or {}),
                        "sanitized_summary": redact_sensitive_payload(a.sanitized_summary or {}),
                        "model_id": a.model_id,
                        "input_tokens": a.input_tokens,
                        "output_tokens": a.output_tokens,
                        "total_tokens": a.total_tokens,
                        "created_at": (_as_aware_utc(a.created_at) or _utc_now()).isoformat(),
                    }
                    for a in audits
                ],
            }

    @staticmethod
    def _scrub_public(value: Any) -> Any:
        """Remove internal/provider/encrypted keys before returning UI-facing history."""
        blocked_keys = {
            "thought_signature",
            "provider_metadata",
            "confirmation_id",
            "confirmation_id_enc",
            "extra_approval_token",
            "extra_approval_token_enc",
            "pending_confirmation_id_enc",
            "pending_extra_approval_token_enc",
            "raw_response",
            "reasoning",
            "thinking",
            "tool_audit",
            "token",
            "bearer",
            "authorization",
            "password",
            "api_key",
            "secret",
        }
        redacted = redact_sensitive_payload(value)

        def _strip(node: Any) -> Any:
            if isinstance(node, dict):
                return {k: _strip(v) for k, v in node.items() if str(k).lower() not in blocked_keys}
            if isinstance(node, list):
                return [_strip(item) for item in node]
            return node

        return _strip(redacted)

    def list_sessions_page(
        self,
        *,
        user_id: UUID,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return stably paginated UI-safe sessions owned exclusively by user_id."""
        with self._session() as db:
            total = int(
                db.scalar(
                    select(func.count())
                    .select_from(ChatSession)
                    .where(ChatSession.user_id == user_id)
                )
                or 0
            )
            rows = list(
                db.scalars(
                    select(ChatSession)
                    .where(ChatSession.user_id == user_id)
                    .order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            return {
                "sessions": [
                    {
                        "conversation_id": str(r.id),
                        "title": r.title,
                        "state": r.state,
                        "active_order_id": str(r.active_order_id) if r.active_order_id else None,
                        "last_cart_version": r.last_cart_version,
                        "created_at": (_as_aware_utc(r.created_at) or _utc_now()).isoformat(),
                        "updated_at": (_as_aware_utc(r.updated_at) or _utc_now()).isoformat(),
                        "expires_at": (
                            _as_aware_utc(r.expires_at).isoformat() if r.expires_at else None
                        ),
                    }
                    for r in rows
                ],
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": (offset + len(rows)) < total,
            }

    def list_messages_page(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return chronologically ordered, paginated, UI-safe messages for an owned session."""
        with self._session() as db:
            exists = db.scalar(
                select(ChatSession.id).where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                )
            )
            if exists is None:
                raise AgentError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="SESSION_NOT_FOUND",
                    message="Conversation not found.",
                )
            total = int(
                db.scalar(
                    select(func.count())
                    .select_from(ChatMessage)
                    .where(ChatMessage.session_id == conversation_id)
                )
                or 0
            )
            msgs = list(
                db.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == conversation_id)
                    .order_by(ChatMessage.seq.asc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            return {
                "conversation_id": str(conversation_id),
                "messages": [
                    {
                        "seq": m.seq,
                        "role": m.role,
                        "content": str(redact_sensitive_payload(m.content)),
                        "structured_payload": (
                            self._scrub_public(m.structured_payload)
                            if m.structured_payload is not None
                            else None
                        ),
                        "created_at": (_as_aware_utc(m.created_at) or _utc_now()).isoformat(),
                    }
                    for m in msgs
                ],
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": (offset + len(msgs)) < total,
            }

    def get_session_detail_safe(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        messages_limit: int = 50,
        messages_offset: int = 0,
    ) -> dict[str, Any]:
        """Return UI-safe session detail without raw audit logs or encrypted vault fields."""
        with self._session() as db, db.begin():
            row = db.scalar(
                select(ChatSession).where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                )
            )
            if row is None:
                raise AgentError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="SESSION_NOT_FOUND",
                    message="Conversation not found.",
                )
            pending = self._clear_expired_pending_on_read(db, row)
            msg_total = int(
                db.scalar(
                    select(func.count())
                    .select_from(ChatMessage)
                    .where(ChatMessage.session_id == row.id)
                )
                or 0
            )
            msgs = list(
                db.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == row.id)
                    .order_by(ChatMessage.seq.asc())
                    .offset(messages_offset)
                    .limit(messages_limit)
                )
            )
            return {
                "conversation_id": str(row.id),
                "title": row.title,
                "state": row.state,
                "version": row.version,
                "active_order_id": str(row.active_order_id) if row.active_order_id else None,
                "last_cart_version": row.last_cart_version,
                "constraints": self._scrub_public(row.constraints_json or {}),
                "display_context": self._scrub_public(row.display_context_json or {}),
                "pending_clarification": (
                    self._scrub_public(row.pending_clarification_json)
                    if row.pending_clarification_json
                    else None
                ),
                "pending_preview": pending.to_ui_summary() if pending else None,
                "created_at": (_as_aware_utc(row.created_at) or _utc_now()).isoformat(),
                "updated_at": (_as_aware_utc(row.updated_at) or _utc_now()).isoformat(),
                "expires_at": (
                    _as_aware_utc(row.expires_at).isoformat() if row.expires_at else None
                ),
                "messages": [
                    {
                        "seq": m.seq,
                        "role": m.role,
                        "content": str(redact_sensitive_payload(m.content)),
                        "structured_payload": (
                            self._scrub_public(m.structured_payload)
                            if m.structured_payload is not None
                            else None
                        ),
                        "created_at": (_as_aware_utc(m.created_at) or _utc_now()).isoformat(),
                    }
                    for m in msgs
                ],
                "messages_total": msg_total,
                "messages_has_more": (messages_offset + len(msgs)) < msg_total,
            }

    def _lock_idempotency(
        self, db: Session, user_id: UUID, client_request_id: str
    ) -> ChatRequestIdempotency | None:
        stmt = select(ChatRequestIdempotency).where(
            ChatRequestIdempotency.user_id == user_id,
            ChatRequestIdempotency.client_request_id == client_request_id,
        )
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        return db.scalar(stmt)

    def claim_request_id(
        self,
        *,
        user_id: UUID,
        client_request_id: str,
        request_hash: str,
        lease_seconds: float,
        ttl_hours: int = 24,
    ) -> RequestClaimResult:
        """Atomically claim, replay, or reject a per-user client_request_id."""
        with self._session() as db, db.begin():
            now = _db_now(db)
            # Opportunistic per-user retention pruning (keeps table bounded without full scans).
            db.execute(
                delete(ChatRequestIdempotency).where(
                    ChatRequestIdempotency.user_id == user_id,
                    ChatRequestIdempotency.expires_at <= now,
                )
            )
            attempt_token = uuid4()
            values = {
                "user_id": user_id,
                "client_request_id": client_request_id,
                "request_hash": request_hash,
                "conversation_id": None,
                "status": "in_progress",
                "attempt_token": attempt_token,
                "wrote_mutation": False,
                "response_events_json": None,
                "error_code": None,
                "http_status": None,
                "lease_expires_at": now + timedelta(seconds=lease_seconds),
                "created_at": now,
                "updated_at": now,
                "expires_at": now + timedelta(hours=ttl_hours),
            }
            dialect = db.get_bind().dialect.name
            if dialect == "postgresql":
                ins = (
                    pg_insert(ChatRequestIdempotency)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=["user_id", "client_request_id"])
                    .returning(ChatRequestIdempotency.client_request_id)
                )
                if db.scalar(ins) is not None:
                    return RequestClaimResult(outcome="acquired", attempt_token=attempt_token)
            elif dialect == "sqlite":
                ins_sq = (
                    sqlite_insert(ChatRequestIdempotency)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=["user_id", "client_request_id"])
                )
                if db.execute(ins_sq).rowcount == 1:
                    return RequestClaimResult(outcome="acquired", attempt_token=attempt_token)
            else:
                if db.get(ChatRequestIdempotency, (user_id, client_request_id)) is None:
                    db.add(ChatRequestIdempotency(**values))
                    db.flush()
                    return RequestClaimResult(outcome="acquired", attempt_token=attempt_token)

            row = self._lock_idempotency(db, user_id, client_request_id)
            if row is None:
                return RequestClaimResult(outcome="in_progress")
            if row.request_hash != request_hash:
                return RequestClaimResult(
                    outcome="conflict",
                    conversation_id=row.conversation_id,
                    error_code="REQUEST_ID_CONFLICT",
                )
            if row.status == "completed" and row.response_events_json is not None:
                scrubbed = self._scrub_public(row.response_events_json)
                replay_list = (
                    [
                        ev
                        for ev in scrubbed
                        if not (isinstance(ev, dict) and CHECKOUT_CORRELATION_MARKER_KEY in ev)
                    ]
                    if isinstance(scrubbed, list)
                    else []
                )
                return RequestClaimResult(
                    outcome="replay",
                    conversation_id=row.conversation_id,
                    replay_events=replay_list,
                )
            lease_exp = _as_aware_utc(row.lease_expires_at)
            if row.status == "in_progress" and lease_exp is not None and lease_exp > now:
                return RequestClaimResult(
                    outcome="in_progress",
                    conversation_id=row.conversation_id,
                    error_code="REQUEST_IN_PROGRESS",
                )
            if row.status == "failed_uncertain" or row.wrote_mutation:
                if row.status != "failed_uncertain":
                    row.status = "failed_uncertain"
                    row.error_code = row.error_code or "REQUEST_OUTCOME_UNCERTAIN"
                    row.updated_at = now
                return RequestClaimResult(
                    outcome="uncertain",
                    conversation_id=row.conversation_id,
                    error_code="REQUEST_OUTCOME_UNCERTAIN",
                )
            # Safe retry: prior attempt failed pre-write (or lease expired before any mutation).
            upd = (
                update(ChatRequestIdempotency)
                .where(
                    ChatRequestIdempotency.user_id == user_id,
                    ChatRequestIdempotency.client_request_id == client_request_id,
                    ChatRequestIdempotency.request_hash == request_hash,
                    ChatRequestIdempotency.wrote_mutation.is_(False),
                    or_(
                        ChatRequestIdempotency.status == "failed_safe",
                        ChatRequestIdempotency.lease_expires_at <= now,
                    ),
                )
                .values(
                    status="in_progress",
                    attempt_token=attempt_token,
                    error_code=None,
                    http_status=None,
                    response_events_json=None,
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    updated_at=now,
                    expires_at=now + timedelta(hours=ttl_hours),
                )
            )
            if db.execute(upd, execution_options={"synchronize_session": False}).rowcount == 1:
                return RequestClaimResult(
                    outcome="acquired",
                    conversation_id=row.conversation_id,
                    attempt_token=attempt_token,
                )
            return RequestClaimResult(
                outcome="in_progress",
                conversation_id=row.conversation_id,
                error_code="REQUEST_IN_PROGRESS",
            )

    def attach_request_conversation(
        self,
        *,
        user_id: UUID,
        client_request_id: str,
        request_hash: str,
        conversation_id: UUID,
        attempt_token: UUID | None = None,
    ) -> None:
        conds = [
            ChatRequestIdempotency.user_id == user_id,
            ChatRequestIdempotency.client_request_id == client_request_id,
            ChatRequestIdempotency.request_hash == request_hash,
        ]
        if attempt_token is not None:
            conds.append(ChatRequestIdempotency.attempt_token == attempt_token)
        with self._session() as db, db.begin():
            db.execute(
                update(ChatRequestIdempotency)
                .where(*conds)
                .values(conversation_id=conversation_id, updated_at=_db_now(db))
            )

    def verify_turn_lease_active(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
    ) -> bool:
        """Return True strictly while turn_id holds an unexpired lease on the owned session."""
        with self._session() as db:
            now = _db_now(db)
            found = db.scalar(
                select(ChatSession.id).where(
                    ChatSession.id == conversation_id,
                    ChatSession.user_id == user_id,
                    ChatSession.active_turn_id == turn_id,
                    ChatSession.turn_lease_expires_at > now,
                )
            )
            return found is not None

    def mark_request_mutating(
        self,
        *,
        user_id: UUID,
        client_request_id: str,
        request_hash: str,
        attempt_token: UUID | None = None,
    ) -> None:
        """Write-ahead marker committed BEFORE dispatching any non-idempotent MCP tool."""
        conds = [
            ChatRequestIdempotency.user_id == user_id,
            ChatRequestIdempotency.client_request_id == client_request_id,
            ChatRequestIdempotency.request_hash == request_hash,
            ChatRequestIdempotency.status == "in_progress",
        ]
        if attempt_token is not None:
            conds.append(ChatRequestIdempotency.attempt_token == attempt_token)
        with self._session() as db, db.begin():
            res = db.execute(
                update(ChatRequestIdempotency)
                .where(*conds)
                .values(wrote_mutation=True, updated_at=_db_now(db))
            )
            if res.rowcount != 1:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="REQUEST_LEASE_LOST",
                    message="Request attempt is no longer active; refusing mutation dispatch.",
                    retryable=False,
                )

    def record_checkout_attempt_correlation(
        self,
        *,
        user_id: UUID,
        client_request_id: str,
        request_hash: str,
        conversation_id: UUID,
        preview_ref: UUID,
        confirmation_digest: str,
        attempt_token: UUID | None = None,
    ) -> None:
        """Persist a write-ahead SHA-256 confirmation digest before calling MCP place_order."""
        marker = [
            {
                CHECKOUT_CORRELATION_MARKER_KEY: {
                    "preview_ref": str(preview_ref),
                    "conversation_id": str(conversation_id),
                    "confirmation_digest": confirmation_digest,
                }
            }
        ]
        conds = [
            ChatRequestIdempotency.user_id == user_id,
            ChatRequestIdempotency.client_request_id == client_request_id,
            ChatRequestIdempotency.request_hash == request_hash,
            ChatRequestIdempotency.status == "in_progress",
        ]
        if attempt_token is not None:
            conds.append(ChatRequestIdempotency.attempt_token == attempt_token)
        with self._session() as db, db.begin():
            res = db.execute(
                update(ChatRequestIdempotency)
                .where(*conds)
                .values(
                    wrote_mutation=True,
                    conversation_id=conversation_id,
                    response_events_json=marker,
                    updated_at=_db_now(db),
                )
            )
            if res.rowcount != 1:
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="CHECKOUT_MARKER_FAILED",
                    message=(
                        "Could not persist checkout correlation marker for this active attempt; "
                        "order placement was aborted safely."
                    ),
                    retryable=False,
                )

    def _build_order_summary_readonly(self, db: Session, order: Order) -> dict[str, Any]:
        from app.services.orders import compute_simulated_status

        restaurant = db.get(Restaurant, order.restaurant_id)
        item_count = int(
            db.scalar(
                select(func.coalesce(func.sum(OrderItem.quantity), 0)).where(
                    OrderItem.order_id == order.id
                )
            )
            or 0
        )
        placed_utc = _as_aware_utc(order.created_at) or _utc_now()
        effective_status = compute_simulated_status(placed_utc, _db_now(db), order.status)
        return {
            "order_id": str(order.id),
            "restaurant": {
                "id": restaurant.id if restaurant else order.restaurant_id,
                "name": restaurant.name if restaurant else order.restaurant_id,
                "city": restaurant.city if restaurant else "",
                "cuisine": restaurant.cuisine if restaurant else "",
            },
            "status": effective_status,
            "is_terminal": effective_status in _TERMINAL_STATUSES,
            "can_cancel": effective_status in _CANCELLABLE_STATUSES,
            "item_count": item_count,
            "total": str(Decimal(order.total).quantize(Decimal("0.01"))),
            "placed_at": placed_utc.isoformat(),
            "cancelled_at": (
                _as_aware_utc(order.cancelled_at).isoformat() if order.cancelled_at else None
            ),
        }

    def resolve_checkout_status(
        self,
        *,
        user_id: UUID,
        client_request_id: str,
        conversation_id: UUID | None = None,
        preview_ref: UUID | None = None,
    ) -> dict[str, Any]:
        """Correlate a checkout client_request_id strictly via server-side evidence.

        Never attributes orders heuristically by restaurant ID or total.
        """
        with self._session() as db, db.begin():
            row = db.scalar(
                select(ChatRequestIdempotency).where(
                    ChatRequestIdempotency.user_id == user_id,
                    ChatRequestIdempotency.client_request_id == client_request_id,
                )
            )
            if row is None:
                return {
                    "status": "uncertain",
                    "correlation_source": "none",
                    "conversation_id": conversation_id,
                    "order": None,
                    "pending_preview": None,
                    "error_code": None,
                }
            if (
                row.conversation_id is not None
                and conversation_id is not None
                and row.conversation_id != conversation_id
            ):
                return {
                    "status": "uncertain",
                    "correlation_source": "none",
                    "conversation_id": conversation_id,
                    "order": None,
                    "pending_preview": None,
                    "error_code": None,
                }

            effective_conv_id = row.conversation_id or conversation_id
            pending_preview: dict[str, Any] | None = None
            if effective_conv_id is not None:
                session_row = db.scalar(
                    select(ChatSession).where(
                        ChatSession.id == effective_conv_id,
                        ChatSession.user_id == user_id,
                    )
                )
                if session_row is not None:
                    pending = self._clear_expired_pending_on_read(db, session_row)
                    pending_preview = pending.to_ui_summary() if pending else None

            raw_events = (
                row.response_events_json if isinstance(row.response_events_json, list) else []
            )
            marker: dict[str, Any] | None = None
            for ev in raw_events:
                if isinstance(ev, dict) and isinstance(
                    ev.get(CHECKOUT_CORRELATION_MARKER_KEY), dict
                ):
                    marker = ev[CHECKOUT_CORRELATION_MARKER_KEY]
                    break
            marker_preview_ref = str(marker.get("preview_ref") or "") if marker else ""
            if (
                preview_ref is not None
                and marker_preview_ref
                and marker_preview_ref != str(preview_ref)
            ):
                return {
                    "status": "uncertain",
                    "correlation_source": "none",
                    "conversation_id": effective_conv_id,
                    "order": None,
                    "pending_preview": None,
                    "error_code": None,
                }

            if row.status == "completed":
                for ev in raw_events:
                    if isinstance(ev, dict) and ev.get("type") == "order_placed":
                        raw_oid = ev.get("order_id")
                        try:
                            oid = UUID(str(raw_oid))
                        except (TypeError, ValueError):
                            break
                        order = db.scalar(
                            select(Order).where(Order.id == oid, Order.user_id == user_id)
                        )
                        if order is not None:
                            return {
                                "status": "confirmed",
                                "correlation_source": "idempotency_event",
                                "conversation_id": effective_conv_id,
                                "order": self._build_order_summary_readonly(db, order),
                                "pending_preview": pending_preview,
                                "error_code": None,
                            }
                        return {
                            "status": "uncertain",
                            "correlation_source": "none",
                            "conversation_id": effective_conv_id,
                            "order": None,
                            "pending_preview": pending_preview,
                            "error_code": None,
                        }
                saw_error = next(
                    (ev for ev in raw_events if isinstance(ev, dict) and ev.get("type") == "error"),
                    None,
                )
                saw_extra = any(
                    isinstance(ev, dict) and ev.get("type") == "extra_approval_required"
                    for ev in raw_events
                )
                if saw_extra and saw_error is None:
                    expected_pref = (
                        str(preview_ref) if preview_ref is not None else marker_preview_ref
                    )
                    if (
                        pending_preview is not None
                        and pending_preview.get("stage") == "high_value"
                        and (
                            not expected_pref
                            or str(pending_preview.get("preview_ref") or "") == expected_pref
                        )
                    ):
                        return {
                            "status": "high_value_required",
                            "correlation_source": "idempotency_event",
                            "conversation_id": effective_conv_id,
                            "order": None,
                            "pending_preview": pending_preview,
                            "error_code": None,
                        }
                    return {
                        "status": "uncertain",
                        "correlation_source": "none",
                        "conversation_id": effective_conv_id,
                        "order": None,
                        "pending_preview": None,
                        "error_code": None,
                    }
                # If placement wrote/may still commit (ambiguous timeout/error),
                # never assert not_placed.
                if saw_error is not None:
                    # Verify preserved confirmation digest first so a post-commit error event
                    # never reports not_placed for an order that actually committed.
                    if marker is not None:
                        marker_digest = str(marker.get("confirmation_digest") or "")
                        marker_preview_ref = str(marker.get("preview_ref") or "")
                        marker_conv_id = str(marker.get("conversation_id") or "")
                        preview_ok = preview_ref is None or marker_preview_ref == str(preview_ref)
                        conv_ok = conversation_id is None or marker_conv_id == str(conversation_id)
                        if marker_digest and preview_ok and conv_ok:
                            owned_orders = list(
                                db.scalars(
                                    select(Order).where(
                                        Order.user_id == user_id,
                                        Order.confirmation_id.is_not(None),
                                    )
                                )
                            )
                            matches = [
                                order
                                for order in owned_orders
                                if hmac.compare_digest(
                                    compute_confirmation_correlation_digest(
                                        str(order.confirmation_id)
                                    ),
                                    marker_digest,
                                )
                            ]
                            if len(matches) == 1:
                                return {
                                    "status": "confirmed",
                                    "correlation_source": "confirmation_digest",
                                    "conversation_id": effective_conv_id,
                                    "order": self._build_order_summary_readonly(db, matches[0]),
                                    "pending_preview": None,
                                    "error_code": None,
                                }
                    err_code = (
                        str(saw_error.get("code"))[:64] if saw_error.get("code") else row.error_code
                    )
                    if row.wrote_mutation or err_code == "PLACE_ORDER_AMBIGUOUS":
                        return {
                            "status": "uncertain",
                            "correlation_source": "idempotency_event",
                            "conversation_id": effective_conv_id,
                            "order": None,
                            "pending_preview": pending_preview,
                            "error_code": err_code,
                        }
                    return {
                        "status": "not_placed",
                        "correlation_source": "idempotency_event",
                        "conversation_id": effective_conv_id,
                        "order": None,
                        "pending_preview": pending_preview,
                        "error_code": err_code,
                    }

            if row.status == "failed_safe" and not row.wrote_mutation:
                return {
                    "status": "not_placed",
                    "correlation_source": "idempotency_status",
                    "conversation_id": effective_conv_id,
                    "order": None,
                    "pending_preview": pending_preview,
                    "error_code": row.error_code,
                }

            if marker is not None:
                marker_digest = str(marker.get("confirmation_digest") or "")
                marker_preview_ref = str(marker.get("preview_ref") or "")
                marker_conv_id = str(marker.get("conversation_id") or "")
                preview_ok = preview_ref is None or marker_preview_ref == str(preview_ref)
                conv_ok = conversation_id is None or marker_conv_id == str(conversation_id)
                if marker_digest and preview_ok and conv_ok:
                    owned_orders = list(
                        db.scalars(
                            select(Order).where(
                                Order.user_id == user_id,
                                Order.confirmation_id.is_not(None),
                            )
                        )
                    )
                    matches = [
                        order
                        for order in owned_orders
                        if hmac.compare_digest(
                            compute_confirmation_correlation_digest(order.confirmation_id),
                            marker_digest,
                        )
                    ]
                    if len(matches) == 1:
                        return {
                            "status": "confirmed",
                            "correlation_source": "confirmation_digest",
                            "conversation_id": effective_conv_id,
                            "order": self._build_order_summary_readonly(db, matches[0]),
                            "pending_preview": pending_preview,
                            "error_code": None,
                        }

            return {
                "status": "uncertain",
                "correlation_source": "none",
                "conversation_id": effective_conv_id,
                "order": None,
                "pending_preview": pending_preview,
                "error_code": row.error_code,
            }

    def finalize_request_id(
        self,
        *,
        user_id: UUID,
        client_request_id: str,
        request_hash: str,
        status: Literal["completed", "failed_uncertain", "failed_safe"],
        attempt_token: UUID | None = None,
        response_events: list[dict[str, Any]] | None = None,
        error_code: str | None = None,
        http_status: int | None = None,
        wrote_mutation: bool = False,
        conversation_id: UUID | None = None,
        ttl_hours: int = 24,
    ) -> None:
        with self._session() as db, db.begin():
            row = self._lock_idempotency(db, user_id, client_request_id)
            if row is None or row.request_hash != request_hash:
                return
            if attempt_token is not None and row.attempt_token != attempt_token:
                return
            now = _db_now(db)
            effective_mut = bool(row.wrote_mutation or wrote_mutation)
            # Never downgrade an uncertain write back to failed_safe.
            effective_status = (
                "failed_uncertain" if status == "failed_safe" and effective_mut else status
            )
            values: dict[str, Any] = {
                "status": effective_status,
                "wrote_mutation": effective_mut,
                "error_code": error_code[:64] if error_code else None,
                "http_status": http_status,
                "lease_expires_at": now,
                "updated_at": now,
                "expires_at": now + timedelta(hours=ttl_hours),
            }
            if conversation_id is not None:
                values["conversation_id"] = conversation_id
            if response_events is not None and effective_status == "completed":
                scrubbed = self._scrub_public(response_events)
                next_events = scrubbed if isinstance(scrubbed, list) else []
                # Preserve any write-ahead correlation marker internally so preview_ref checks
                # remain enforceable even after completion; claim_request_id strips it on replay.
                if isinstance(row.response_events_json, list):
                    for existing_ev in row.response_events_json:
                        if (
                            isinstance(existing_ev, dict)
                            and CHECKOUT_CORRELATION_MARKER_KEY in existing_ev
                        ):
                            next_events.append(existing_ev)
                            break
                values["response_events_json"] = next_events
            conds = [
                ChatRequestIdempotency.user_id == user_id,
                ChatRequestIdempotency.client_request_id == client_request_id,
                ChatRequestIdempotency.request_hash == request_hash,
            ]
            if attempt_token is not None:
                conds.append(ChatRequestIdempotency.attempt_token == attempt_token)
            db.execute(
                update(ChatRequestIdempotency).where(*conds).values(**values),
                execution_options={"synchronize_session": False},
            )


class DatabaseQuotaLimiter:
    """Shared DB-backed LLM quota limiter (safe across Vercel serverless instances)."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        global_rpm: int | None = None,
        global_rpd: int | None = None,
        user_rpm: int | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._global_rpm = settings.agent_rpm_limit if global_rpm is None else global_rpm
        self._global_rpd = settings.agent_rpd_limit if global_rpd is None else global_rpd
        self._user_rpm = settings.agent_user_rpm_limit if user_rpm is None else user_rpm

    def _increment_bucket(
        self, db: Session, *, scope_key: str, window_expires_at: datetime, limit: int
    ) -> bool:
        dialect = db.get_bind().dialect.name
        if dialect == "postgresql":
            stmt = (
                pg_insert(LlmQuotaBucket)
                .values(
                    scope_key=scope_key,
                    window_expires_at=window_expires_at,
                    request_count=1,
                )
                .on_conflict_do_update(
                    index_elements=[LlmQuotaBucket.scope_key],
                    set_={"request_count": LlmQuotaBucket.request_count + 1},
                    where=LlmQuotaBucket.request_count < limit,
                )
                .returning(LlmQuotaBucket.request_count)
            )
            return db.scalar(stmt) is not None
        if dialect == "sqlite":
            insert_stmt = sqlite_insert(LlmQuotaBucket).values(
                scope_key=scope_key,
                window_expires_at=window_expires_at,
                request_count=0,
            )
            db.execute(insert_stmt.on_conflict_do_nothing(index_elements=["scope_key"]))
            upd = (
                update(LlmQuotaBucket)
                .where(
                    LlmQuotaBucket.scope_key == scope_key,
                    LlmQuotaBucket.request_count < limit,
                )
                .values(request_count=LlmQuotaBucket.request_count + 1)
            )
            return db.execute(upd).rowcount == 1
        # Generic fallback (unused outside PG/SQLite tests).
        row = db.get(LlmQuotaBucket, scope_key)
        if row is None:
            db.add(
                LlmQuotaBucket(
                    scope_key=scope_key,
                    window_expires_at=window_expires_at,
                    request_count=1,
                )
            )
            return True
        if row.request_count >= limit:
            return False
        row.request_count += 1
        return True

    def acquire_request_slot(self, *, user_id: UUID) -> None:
        """Atomically consume one slot from global RPM, global RPD, and per-user RPM."""
        db = self._session_factory()
        try:
            with db.begin():
                now = _db_now(db)
                minute_key = now.strftime("%Y%m%dT%H%M")
                # Gemini resets daily free-tier RPD at midnight Pacific (DST-aware).
                day_key = now.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y%m%d")
                minute_exp = now + timedelta(minutes=2)
                day_exp = now + timedelta(days=2)

                checks = (
                    (f"global:rpd:{day_key}", day_exp, self._global_rpd, "daily quota"),
                    (f"global:rpm:{minute_key}", minute_exp, self._global_rpm, "per-minute quota"),
                    (
                        f"user:{user_id}:rpm:{minute_key}",
                        minute_exp,
                        self._user_rpm,
                        "per-user rate limit",
                    ),
                )
                for key, exp, limit, label in checks:
                    if not self._increment_bucket(
                        db, scope_key=key, window_expires_at=exp, limit=limit
                    ):
                        raise ProviderRateLimitError(
                            f"LLM request paused ({label} reached). Please retry shortly."
                        )
        finally:
            db.close()
