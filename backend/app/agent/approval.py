"""Deterministic order approval gate executing strictly outside the LLM.

Guarantees:
- place_order is withheld from LLM_EXPOSED_MCP_TOOLS and called ONLY from this module.
- Preview-before-approval: preview_order terminates the turn before approval can be checked.
- Standard approval (total <= INR 2000.00): 1 distinct explicit approval action/turn.
- High-value approval (total > INR 2000.00): 2 distinct explicit approval actions/turns.
- Pending approval slot is atomically consumed BEFORE calling MCP place_order (anti-replay).
- Ambiguous place_order transport/timeout failures are never auto-retried; cart is reconciled.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import anyio

from app.agent.constraints import parse_approval_text
from app.agent.contracts import (
    PendingPreviewRef,
    ToolExecutionTrace,
)
from app.agent.errors import AgentError, McpClientError
from app.agent.events import (
    AgentEvent,
    ApprovalRequiredEvent,
    CartUpdatedEvent,
    ErrorEvent,
    ExtraApprovalRequiredEvent,
    OrderPlacedEvent,
    OrderPreviewEvent,
    TextDeltaEvent,
)
from app.agent.mcp_client import McpToolClient
from app.agent.state import (
    ApprovalAction,
    ApprovalBinding,
    ApprovalVaultProtocol,
    ConversationSnapshot,
    ConversationState,
    ConversationStoreProtocol,
    PendingApprovalRecord,
    compute_confirmation_correlation_digest,
    compute_constraints_hash,
)
from app.schemas.cart import CartSnapshot


def _parse_iso_dt(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass(slots=True)
class ApprovalGateOutcome:
    """Result returned by ApprovalGate to the orchestrator."""

    handled: bool
    state: ConversationState
    pending_approval: PendingApprovalRecord | None
    active_order_id: UUID | None = None
    last_cart_version: int | None = None
    assistant_text: str = ""
    events: list[AgentEvent] | None = None
    traces: list[ToolExecutionTrace] | None = None
    cart_snapshot: CartSnapshot | None = None
    reconciled_after_error: bool = False


class ApprovalGate:
    """Server-controlled confirmation and ₹2,000 dual-approval state gate."""

    def __init__(
        self,
        *,
        store: ConversationStoreProtocol,
        vault: ApprovalVaultProtocol,
    ) -> None:
        self._store = store
        self._vault = vault

    def seal_preview(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        server_preview: dict[str, Any],
        active_constraints: dict[str, Any],
    ) -> tuple[PendingApprovalRecord, PendingPreviewRef]:
        """Encrypt preview secrets into a binding-verified PendingApprovalRecord."""
        preview_ref = uuid4()
        confirmation_id = str(server_preview.get("confirmation_id") or "").strip()
        if not confirmation_id:
            raise AgentError(
                code="PREVIEW_MISSING_CONFIRMATION",
                message="Order preview did not return a confirmation binding.",
            )
        cart_version = int(server_preview["cart_version"])
        total = Decimal(str(server_preview["total"])).quantize(Decimal("0.01"))
        restaurant_id = str(server_preview["restaurant_id"])
        restaurant_name = str(server_preview["restaurant_name"])
        delivery_info = server_preview.get("delivery") or {}
        delivery_address = str(delivery_info.get("address") or "")
        expires_at = _parse_iso_dt(server_preview["expires_at"])
        requires_extra = bool(
            server_preview.get("requires_extra_approval", total > Decimal("2000.00"))
        )
        constraints_hash = compute_constraints_hash(active_constraints)

        binding = ApprovalBinding(
            user_id=user_id,
            conversation_id=conversation_id,
            preview_ref=preview_ref,
            cart_version=cart_version,
            total=total,
            restaurant_id=restaurant_id,
            delivery_address=delivery_address,
            constraints_hash=constraints_hash,
            expires_at=expires_at,
        )
        conf_enc = self._vault.encrypt_secret(
            secret=confirmation_id,
            kind="confirmation_id",
            binding=binding,
        )
        extra_enc: str | None = None
        if requires_extra:
            raw_extra = str(server_preview.get("extra_approval_token") or "").strip()
            if not raw_extra:
                raise AgentError(
                    code="PREVIEW_MISSING_EXTRA_TOKEN",
                    message="High-value order preview did not return required approval token.",
                )
            extra_enc = self._vault.encrypt_secret(
                secret=raw_extra,
                kind="extra_approval_token",
                binding=binding,
            )

        record = PendingApprovalRecord(
            preview_ref=preview_ref,
            confirmation_id_enc=conf_enc,
            extra_approval_token_enc=extra_enc,
            cart_version=cart_version,
            total=total,
            delivery_address=delivery_address,
            restaurant_id=restaurant_id,
            requires_extra_approval=requires_extra,
            stage="initial",
            expires_at=expires_at,
            constraints_hash=constraints_hash,
        )
        ui_ref = PendingPreviewRef(
            preview_ref=preview_ref,
            cart_version=cart_version,
            restaurant_id=restaurant_id,
            restaurant_name=restaurant_name,
            total=total,
            expires_at=expires_at,
            requires_extra_approval=requires_extra,
            stage="initial",
        )
        return record, ui_ref

    @staticmethod
    def build_preview_events(
        *,
        conversation_id: UUID,
        turn_id: UUID,
        seq_fn,
        ui_ref: PendingPreviewRef,
        safe_preview: dict[str, Any],
        effective_diet: str | None = None,
        excluded_allergens: list[str] | None = None,
    ) -> tuple[list[AgentEvent], str]:
        delivery = safe_preview.get("delivery") or {}
        address = str(delivery.get("address") or "")
        city_val = str(delivery.get("city")).strip() if delivery.get("city") else None
        uses_fallback = (
            bool(delivery.get("uses_city_fallback"))
            if "uses_city_fallback" in delivery and delivery.get("uses_city_fallback") is not None
            else None
        )
        eta = int(safe_preview.get("estimated_eta_minutes") or 0)
        total = Decimal(str(safe_preview["total"])).quantize(Decimal("0.01"))
        items = list(safe_preview.get("items") or [])
        eff_budget_raw = safe_preview.get("effective_budget")
        rem_budget_raw = safe_preview.get("remaining_budget")
        eff_budget = (
            Decimal(str(eff_budget_raw)).quantize(Decimal("0.01"))
            if eff_budget_raw is not None
            else None
        )
        rem_budget = (
            Decimal(str(rem_budget_raw)).quantize(Decimal("0.01"))
            if rem_budget_raw is not None
            else None
        )
        raw_constraints = safe_preview.get("order_constraints")
        safe_constraints = dict(raw_constraints) if isinstance(raw_constraints, dict) else None
        special_instr = (
            str(safe_preview["special_instructions"]).strip()
            if safe_preview.get("special_instructions")
            else None
        )
        events: list[AgentEvent] = [
            OrderPreviewEvent(
                conversation_id=conversation_id,
                turn_id=turn_id,
                seq=seq_fn(),
                preview=ui_ref,
                restaurant_id=str(safe_preview["restaurant_id"]),
                restaurant_name=str(safe_preview["restaurant_name"]),
                items=items,
                subtotal=Decimal(str(safe_preview["subtotal"])).quantize(Decimal("0.01")),
                delivery_fee=Decimal(str(safe_preview["delivery_fee"])).quantize(Decimal("0.01")),
                platform_fee=Decimal(str(safe_preview["platform_fee"])).quantize(Decimal("0.01")),
                tax=Decimal(str(safe_preview["tax"])).quantize(Decimal("0.01")),
                total=total,
                delivery_address=address,
                city=city_val,
                uses_city_fallback=uses_fallback,
                estimated_eta_minutes=eta,
                effective_budget=eff_budget,
                remaining_budget=rem_budget,
                effective_diet=effective_diet,
                excluded_allergens=list(excluded_allergens) if excluded_allergens else None,
                order_constraints=safe_constraints,
                special_instructions=special_instr,
                approval_instructions=(
                    "Because this total exceeds ₹2,000.00, two separate explicit "
                    "confirmations are required before placing this simulated order."
                    if ui_ref.requires_extra_approval
                    else "Review the total and delivery details, then confirm explicitly to "
                    "place this simulated order."
                ),
            ),
            ApprovalRequiredEvent(
                conversation_id=conversation_id,
                turn_id=turn_id,
                seq=seq_fn(),
                preview_ref=ui_ref.preview_ref,
                total=total,
                expires_at=ui_ref.expires_at,
                prompt=(
                    f"Order preview ready for {ui_ref.restaurant_name}: ₹{total:.2f}, "
                    f"ETA {eta} min, delivering to {address}. "
                    "Please confirm explicitly to proceed."
                ),
            ),
        ]
        summary_lines = [f"Order preview for **{ui_ref.restaurant_name}**:"]
        for item in items:
            summary_lines.append(
                f"- {item.get('dish_name')} × {item.get('quantity')} — ₹{item.get('line_total')}"
            )
        summary_lines.append(
            f"Payable total: ₹{total:.2f} (all-inclusive) | ETA: {eta} min | Deliver to: {address}."
        )
        if ui_ref.requires_extra_approval:
            summary_lines.append(
                "Because this total exceeds ₹2,000.00, two separate explicit approvals "
                "are required."
            )
        summary_lines.append("Please reply explicitly to approve or reject this order.")
        return events, "\n".join(summary_lines)

    async def evaluate_and_execute(
        self,
        *,
        snapshot: ConversationSnapshot,
        turn_id: UUID,
        user_message: str,
        approval_action: ApprovalAction | None,
        mcp: McpToolClient,
        seq_fn,
        on_before_mutation: Callable[[], Awaitable[None]] | None = None,
        on_before_place_order: Callable[[UUID, UUID, str], Awaitable[None]] | None = None,
    ) -> ApprovalGateOutcome:
        """Process structured button actions or standalone approval turns outside the LLM."""
        pending = snapshot.pending_approval
        events: list[AgentEvent] = []
        traces: list[ToolExecutionTrace] = []

        # Defense-in-depth: never accept conflicting mixed approval_action + text payloads.
        if approval_action is not None and (user_message or "").strip():
            msg = (
                "Cannot combine a structured approval action with a text message in the same "
                "turn. Please submit one unambiguous action."
            )
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code="CONTRADICTORY_CONSENT",
                    message=msg,
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state=snapshot.state,
                pending_approval=pending,
                active_order_id=snapshot.active_order_id,
                last_cart_version=snapshot.last_cart_version,
                assistant_text=msg,
                events=events,
            )

        # Structured button action always routes through the deterministic gate.
        if approval_action is not None:
            if pending is None:
                events.append(
                    ErrorEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=seq_fn(),
                        code="APPROVAL_MISSING",
                        message="No pending order preview is awaiting approval.",
                        retryable=False,
                    )
                )
                return ApprovalGateOutcome(
                    handled=True,
                    state="CART_ACTIVE" if snapshot.last_cart_version else "IDLE",
                    pending_approval=None,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=snapshot.last_cart_version,
                    assistant_text="There is no active order preview to approve right now.",
                    events=events,
                )
            if approval_action.type == "reject_preview":
                if approval_action.preview_ref != pending.preview_ref:
                    events.append(
                        ErrorEvent(
                            conversation_id=snapshot.id,
                            turn_id=turn_id,
                            seq=seq_fn(),
                            code="APPROVAL_MISMATCH",
                            message="Rejection does not match the active order preview.",
                            retryable=False,
                        )
                    )
                    return ApprovalGateOutcome(
                        handled=True,
                        state=snapshot.state,
                        pending_approval=pending,
                        active_order_id=snapshot.active_order_id,
                        last_cart_version=snapshot.last_cart_version,
                        assistant_text=(
                            "That approval reference does not match your current preview."
                        ),
                        events=events,
                    )
                await anyio.to_thread.run_sync(
                    lambda: self._store.consume_pending_approval_atomic(
                        user_id=snapshot.user_id,
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        preview_ref=pending.preview_ref,
                        expected_stage=pending.stage,
                    )
                )
                msg = (
                    "Preview cancelled. Your cart is still intact — "
                    "tell me what you'd like to change."
                )
                events.append(
                    TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=seq_fn(),
                        text=msg,
                    )
                )
                return ApprovalGateOutcome(
                    handled=True,
                    state="CART_ACTIVE",
                    pending_approval=None,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=snapshot.last_cart_version,
                    assistant_text=msg,
                    events=events,
                )
            expected_stage = "initial" if approval_action.type == "confirm_order" else "high_value"
            if (
                approval_action.preview_ref != pending.preview_ref
                or pending.stage != expected_stage
            ):
                events.append(
                    ErrorEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=seq_fn(),
                        code="APPROVAL_MISMATCH",
                        message="Approval does not match the active preview or stage.",
                        retryable=False,
                    )
                )
                return ApprovalGateOutcome(
                    handled=True,
                    state=snapshot.state,
                    pending_approval=pending,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=snapshot.last_cart_version,
                    assistant_text=(
                        "That confirmation action does not match the active order preview stage."
                    ),
                    events=events,
                )
        else:
            # Plain-text turn handling when awaiting confirmation or extra approval.
            if pending is None:
                return ApprovalGateOutcome(
                    handled=False,
                    state=snapshot.state,
                    pending_approval=None,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=snapshot.last_cart_version,
                )
            verdict = parse_approval_text(user_message)
            if verdict == "reject":
                await anyio.to_thread.run_sync(
                    lambda: self._store.consume_pending_approval_atomic(
                        user_id=snapshot.user_id,
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        preview_ref=pending.preview_ref,
                        expected_stage=pending.stage,
                    )
                )
                msg = "Okay, I cancelled that order preview. Your cart is unchanged."
                events.append(
                    TextDeltaEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=seq_fn(),
                        text=msg,
                    )
                )
                return ApprovalGateOutcome(
                    handled=True,
                    state="CART_ACTIVE",
                    pending_approval=None,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=snapshot.last_cart_version,
                    assistant_text=msg,
                    events=events,
                )
            if verdict == "other":
                # Non-standalone consent: invalidate stale preview before LLM handles edit.
                return ApprovalGateOutcome(
                    handled=False,
                    state="CART_ACTIVE",
                    pending_approval=None,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=snapshot.last_cart_version,
                )
            expected_stage = pending.stage

        # Verify preview has not expired and matches current live cart & active constraints.
        now = datetime.now(UTC)
        if pending.expires_at <= now:
            with contextlib.suppress(AgentError):
                self._store.consume_pending_approval_atomic(
                    user_id=snapshot.user_id,
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    preview_ref=pending.preview_ref,
                    expected_stage=pending.stage,
                )
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code="APPROVAL_EXPIRED",
                    message="Your order preview expired. Please request a fresh preview.",
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=snapshot.last_cart_version,
                assistant_text=(
                    "That order preview has expired. Ask me to preview your order again."
                ),
                events=events,
            )

        current_hash = compute_constraints_hash(snapshot.constraints)
        if current_hash != pending.constraints_hash:
            self._store.consume_pending_approval_atomic(
                user_id=snapshot.user_id,
                conversation_id=snapshot.id,
                turn_id=turn_id,
                preview_ref=pending.preview_ref,
                expected_stage=pending.stage,
            )
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code="APPROVAL_MISMATCH",
                    message="Constraints changed since preview. Please preview again.",
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=snapshot.last_cart_version,
                assistant_text="Your active constraints changed, so I cleared that preview.",
                events=events,
            )

        # Authoritative cart freshness check via complete server_data (never truncated .data!).
        cart_res = await mcp.call_tool("view_cart", {})
        traces.extend(mcp.traces[-1:])
        live_cart = (
            cart_res.server_data if cart_res.server_data is not None else (cart_res.data or {})
        )
        if (
            not cart_res.ok
            or live_cart.get("is_empty")
            or int(live_cart.get("version") or 0) != pending.cart_version
            or Decimal(str(live_cart.get("total") or "0.00")).quantize(Decimal("0.01"))
            != pending.total
        ):
            self._store.consume_pending_approval_atomic(
                user_id=snapshot.user_id,
                conversation_id=snapshot.id,
                turn_id=turn_id,
                preview_ref=pending.preview_ref,
                expected_stage=pending.stage,
            )
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code="CART_MODIFIED",
                    message="Your cart changed since the preview. Please preview again.",
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="IDLE" if live_cart.get("is_empty") else "CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=int(live_cart.get("version") or 0) or None,
                assistant_text=(
                    "Your cart changed after previewing, so I invalidated that approval."
                ),
                events=events,
                traces=traces,
            )

        if live_cart.get("is_open") is False or live_cart.get("compatible_with_profile") is False:
            issues = list(live_cart.get("constraint_issues") or [])
            err_code = (
                "CLOSED_RESTAURANT"
                if live_cart.get("is_open") is False
                else (str(issues[0]) if issues else "CART_MODIFIED")
            )
            err_msg = (
                "This kitchen is now closed. Update your cart and request a fresh preview."
                if err_code == "CLOSED_RESTAURANT"
                else (
                    "Your cart no longer matches your current preferences or budget. "
                    "Review your cart before confirming."
                )
            )
            self._store.consume_pending_approval_atomic(
                user_id=snapshot.user_id,
                conversation_id=snapshot.id,
                turn_id=turn_id,
                preview_ref=pending.preview_ref,
                expected_stage=pending.stage,
            )
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code=err_code,
                    message=err_msg,
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=int(live_cart.get("version") or 0) or None,
                assistant_text=err_msg,
                events=events,
                traces=traces,
            )

        # High-value orders (> ₹2,000.00): first explicit approval advances to stage 'high_value'
        # and waits for a DISTINCT subsequent explicit turn/button click!
        if pending.requires_extra_approval and pending.stage == "initial":
            elevated = pending.model_copy(update={"stage": "high_value"})
            prompt_msg = (
                f"High-value confirmation required: payable total is ₹{pending.total:.2f} "
                "(above ₹2,000.00). Please give a second explicit confirmation to place this order."
            )
            events.append(
                ExtraApprovalRequiredEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    preview_ref=pending.preview_ref,
                    total=pending.total,
                    expires_at=pending.expires_at,
                    prompt=prompt_msg,
                )
            )
            events.append(
                TextDeltaEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    text=prompt_msg,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="AWAITING_EXTRA_APPROVAL",
                pending_approval=elevated,
                active_order_id=snapshot.active_order_id,
                last_cart_version=pending.cart_version,
                assistant_text=prompt_msg,
                events=events,
                traces=traces,
            )

        # Final stage: atomically consume pending slot BEFORE invoking MCP place_order.
        try:
            consumed = await anyio.to_thread.run_sync(
                lambda: self._store.consume_pending_approval_atomic(
                    user_id=snapshot.user_id,
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    preview_ref=pending.preview_ref,
                    expected_stage=expected_stage,
                )
            )
        except AgentError as exc:
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code=exc.code,
                    message=exc.message,
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=snapshot.last_cart_version,
                assistant_text=exc.message,
                events=events,
                traces=traces,
            )

        binding = ApprovalBinding(
            user_id=snapshot.user_id,
            conversation_id=snapshot.id,
            preview_ref=consumed.preview_ref,
            cart_version=consumed.cart_version,
            total=consumed.total,
            restaurant_id=consumed.restaurant_id,
            delivery_address=consumed.delivery_address,
            constraints_hash=consumed.constraints_hash,
            expires_at=consumed.expires_at,
        )
        confirmation_id = self._vault.decrypt_secret(
            ciphertext=consumed.confirmation_id_enc,
            kind="confirmation_id",
            binding=binding,
        )
        place_args: dict[str, Any] = {
            "confirmation_id": confirmation_id,
            "extra_approval_confirmed": False,
        }
        if consumed.delivery_address:
            place_args["delivery_address"] = consumed.delivery_address
        if consumed.requires_extra_approval:
            if not consumed.extra_approval_token_enc:
                events.append(
                    ErrorEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=seq_fn(),
                        code="EXTRA_APPROVAL_REQUIRED",
                        message="Second approval token is missing; request a fresh preview.",
                        retryable=False,
                    )
                )
                return ApprovalGateOutcome(
                    handled=True,
                    state="CART_ACTIVE",
                    pending_approval=None,
                    active_order_id=snapshot.active_order_id,
                    last_cart_version=consumed.cart_version,
                    assistant_text="High-value approval token missing; please preview again.",
                    events=events,
                    traces=traces,
                )
            extra_token = self._vault.decrypt_secret(
                ciphertext=consumed.extra_approval_token_enc,
                kind="extra_approval_token",
                binding=binding,
            )
            place_args["extra_approval_confirmed"] = True
            place_args["extra_approval_token"] = extra_token

        if on_before_place_order is not None:
            await on_before_place_order(
                snapshot.id,
                consumed.preview_ref,
                compute_confirmation_correlation_digest(confirmation_id),
            )
        elif on_before_mutation is not None:
            await on_before_mutation()
        try:
            placed_res = await mcp.call_tool("place_order", place_args)
            traces.extend(mcp.traces[-1:])
        except McpClientError:
            if mcp.traces and (not traces or traces[-1].call_id != mcp.traces[-1].call_id):
                traces.extend(mcp.traces[-1:])
            # Ambiguous place_order failure: NEVER auto-retry; reconcile authoritative cart state.
            recon_msg = (
                "Order placement encountered a network/timeout error. I did not retry "
                "automatically to prevent duplicate orders. Please check your orders or cart."
            )
            try:
                recon = await mcp.call_tool("view_cart", {})
                if mcp.traces and (not traces or traces[-1].call_id != mcp.traces[-1].call_id):
                    traces.extend(mcp.traces[-1:])
                full_recon = recon.server_data if recon.server_data is not None else recon.data
                if recon.ok and full_recon and full_recon.get("is_empty"):
                    recon_msg += " Your cart is now empty, which may indicate the order succeeded."
            except McpClientError:
                if mcp.traces and (not traces or traces[-1].call_id != mcp.traces[-1].call_id):
                    traces.extend(mcp.traces[-1:])
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code="PLACE_ORDER_AMBIGUOUS",
                    message=recon_msg,
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=snapshot.last_cart_version,
                assistant_text=recon_msg,
                events=events,
                traces=traces,
                reconciled_after_error=True,
            )

        placed = placed_res.server_data if placed_res.server_data is not None else placed_res.data
        if not placed_res.ok or not placed:
            err_code = placed_res.error_code or "PLACE_ORDER_FAILED"
            err_msg = placed_res.error_message or "Order could not be placed."
            events.append(
                ErrorEvent(
                    conversation_id=snapshot.id,
                    turn_id=turn_id,
                    seq=seq_fn(),
                    code=err_code,
                    message=err_msg,
                    retryable=False,
                )
            )
            return ApprovalGateOutcome(
                handled=True,
                state="CART_ACTIVE",
                pending_approval=None,
                active_order_id=snapshot.active_order_id,
                last_cart_version=consumed.cart_version,
                assistant_text=f"Could not place order ({err_code}): {err_msg}",
                events=events,
                traces=traces,
            )

        order_id = UUID(str(placed["order_id"]))
        # Persist confirmed order_id immediately BEFORE optional view_cart refresh or yields.
        await anyio.to_thread.run_sync(
            lambda: self._store.record_placed_order_atomic(
                user_id=snapshot.user_id,
                conversation_id=snapshot.id,
                turn_id=turn_id,
                order_id=order_id,
            )
        )
        total_dec = Decimal(str(placed["total"])).quantize(Decimal("0.01"))
        eta_min = int(placed["estimated_eta_minutes"])
        events.append(
            OrderPlacedEvent(
                conversation_id=snapshot.id,
                turn_id=turn_id,
                seq=seq_fn(),
                order_id=order_id,
                restaurant_name=str(placed["restaurant_name"]),
                total=total_dec,
                estimated_eta_minutes=eta_min,
                delivery_address=str(placed["delivery_address"]),
                extra_approval_confirmed=bool(placed.get("extra_approval_confirmed", False)),
                placed_at=_parse_iso_dt(placed["placed_at"]),
            )
        )
        # Refresh authoritative cart snapshot using complete server_data.
        cart_snap: CartSnapshot | None = None
        new_cart_ver: int | None = None
        try:
            post_cart = await mcp.call_tool("view_cart", {})
            traces.extend(mcp.traces[-1:])
            full_cart = (
                post_cart.server_data if post_cart.server_data is not None else post_cart.data
            )
            if post_cart.ok and full_cart:
                cart_snap = CartSnapshot.model_validate(full_cart)
                new_cart_ver = cart_snap.version
                events.append(
                    CartUpdatedEvent(
                        conversation_id=snapshot.id,
                        turn_id=turn_id,
                        seq=seq_fn(),
                        cart=cart_snap,
                    )
                )
        except (McpClientError, ValueError):
            pass

        order_ref = str(order_id)
        short_ref = f"{order_ref[:8]}…{order_ref[-4:]}" if len(order_ref) > 14 else order_ref
        msg = (
            f"Your simulated order at {placed['restaurant_name']} (ref {short_ref}) is placed — "
            f"₹{total_dec:.2f}, estimated in about {eta_min} min."
        )
        events.append(
            TextDeltaEvent(
                conversation_id=snapshot.id,
                turn_id=turn_id,
                seq=seq_fn(),
                text=msg,
            )
        )
        return ApprovalGateOutcome(
            handled=True,
            state="ORDER_PLACED",
            pending_approval=None,
            active_order_id=order_id,
            last_cart_version=new_cart_ver,
            assistant_text=msg,
            events=events,
            traces=traces,
            cart_snapshot=cart_snap,
        )
