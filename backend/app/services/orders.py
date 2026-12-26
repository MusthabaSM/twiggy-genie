"""Serverless timestamp-driven order lifecycle, tracking, and cancellation services.

Clock & transaction behavior:
- Authoritative state lives strictly in PostgreSQL (`orders`, `order_items`,
  `order_status_history`) — no background threads, sleeps, or in-memory timers.
- On PostgreSQL, `get_database_now(db)` evaluates `clock_timestamp()` (NOT `now()` /
  `transaction_timestamp()`) so elapsed time reflects the actual moment *after* any
  `SELECT ... FOR UPDATE` row lock wait completes.
- On SQLite (unit tests), `get_database_now(db)` reads `CURRENT_TIMESTAMP` normalized to UTC.
- Public services accept an optional `now` override strictly for deterministic tests (never
  exposed on REST or MCP schemas) and `commit=True` (use `commit=False` when participating
  in a caller-managed outer transaction).
- `record_initial_order_status()` NEVER commits — designed for Phase 3B atomic checkout.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import status
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.locations import CityCoordinate
from app.models import Dish, Order, OrderItem, OrderStatusHistory, Restaurant
from app.schemas.orders import (
    CancelOrderResult,
    OrderEstimateInfo,
    OrderItemPreview,
    OrderItemSnapshot,
    OrderListResponse,
    OrderRestaurantSummary,
    OrderStatus,
    OrderStatusEvent,
    OrderSummary,
    TrackOrderResult,
)
from app.services.eta import delivery_minutes, destination, road_km

PROGRESSION_STAGES: tuple[OrderStatus, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)
STAGE_RANK: dict[str, int] = {stage: idx for idx, stage in enumerate(PROGRESSION_STAGES)}
TERMINAL_STATUSES: frozenset[str] = frozenset({"DELIVERED", "CANCELLED"})
CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})
TIMELINE_SORT_RANK: dict[str, int] = {**STAGE_RANK, "CANCELLED": len(PROGRESSION_STAGES)}
SIMULATED_REFUND_NOTE = "Simulated order cancelled; no payment was charged."


def ensure_utc(value: datetime) -> datetime:
    """Normalize naive timestamps (e.g., SQLite) to UTC and convert aware timestamps to UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def get_database_now(db: Session) -> datetime:
    """Fetch current DB wall-clock UTC time (post-lock on PostgreSQL via clock_timestamp())."""
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    if dialect_name == "postgresql":
        raw = db.execute(text("SELECT clock_timestamp()")).scalar_one()
    else:
        raw = db.execute(text("SELECT CURRENT_TIMESTAMP")).scalar_one()
    if isinstance(raw, str):
        parsed = datetime.fromisoformat(raw.replace(" ", "T"))
        return ensure_utc(parsed)
    return ensure_utc(raw)


def stage_thresholds_seconds() -> dict[str, int]:
    """Return configured elapsed-second thresholds measured from Order.created_at."""
    return {
        "PLACED": 0,
        "ACCEPTED": settings.order_stage_seconds_accepted,
        "PREPARING": settings.order_stage_seconds_preparing,
        "OUT_FOR_DELIVERY": settings.order_stage_seconds_out_for_delivery,
        "DELIVERED": settings.order_stage_seconds_delivered,
    }


def parse_order_id(raw_order_id: str | UUID) -> UUID:
    """Validate an order identifier string without leaking internal exceptions."""
    if isinstance(raw_order_id, UUID):
        return raw_order_id
    try:
        return UUID(str(raw_order_id).strip())
    except (ValueError, AttributeError) as exc:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="INVALID_ORDER_ID",
            message="Order ID must be a valid UUID.",
        ) from exc


def compute_simulated_status(
    placed_at: datetime,
    now: datetime,
    current_status: str,
    *,
    thresholds: dict[str, int] | None = None,
) -> OrderStatus:
    """Compute monotonic simulated status without ever regressing or leaving terminal states."""
    if current_status in TERMINAL_STATUSES:
        return current_status  # type: ignore[return-value]

    active_thresholds = thresholds if thresholds is not None else stage_thresholds_seconds()
    elapsed_seconds = max(0.0, (ensure_utc(now) - ensure_utc(placed_at)).total_seconds())

    target_index = 0
    for idx, stage in enumerate(PROGRESSION_STAGES):
        if elapsed_seconds >= active_thresholds[stage]:
            target_index = idx

    current_index = STAGE_RANK.get(current_status, 0)
    return PROGRESSION_STAGES[max(current_index, target_index)]


def missing_intermediate_statuses(current_status: str, target_status: str) -> list[OrderStatus]:
    """Return ordered progression stages strictly after current_status up to target_status."""
    if current_status in TERMINAL_STATUSES or target_status not in STAGE_RANK:
        return []
    current_index = STAGE_RANK.get(current_status, -1)
    target_index = STAGE_RANK[target_status]
    if target_index <= current_index:
        return []
    return list(PROGRESSION_STAGES[current_index + 1 : target_index + 1])


def record_initial_order_status(
    db: Session,
    order: Order,
    *,
    reason: str | None = None,
    occurred_at: datetime | None = None,
) -> OrderStatusHistory:
    """Insert initial PLACED history row inside caller's atomic checkout transaction.

    Does NOT commit. Caller (Phase 3B place_order) owns transaction commit/rollback.
    """
    order.status = "PLACED"
    event_kwargs: dict[str, object] = {
        "order_id": order.id,
        "status": "PLACED",
        "reason": reason,
    }
    if occurred_at is not None:
        event_kwargs["created_at"] = ensure_utc(occurred_at)
    event = OrderStatusHistory(**event_kwargs)
    db.add(event)
    db.flush()
    return event


def _record_history_idempotent(
    db: Session,
    order_id: UUID,
    status_value: str,
    *,
    occurred_at: datetime,
    reason: str | None = None,
) -> None:
    """Persist a status history event idempotently without duplicating (order_id, status)."""
    existing = db.scalar(
        select(OrderStatusHistory.id).where(
            OrderStatusHistory.order_id == order_id,
            OrderStatusHistory.status == status_value,
        )
    )
    if existing is not None:
        return

    timestamp = ensure_utc(occurred_at)
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = (
            pg_insert(OrderStatusHistory)
            .values(
                order_id=order_id,
                status=status_value,
                reason=reason,
                created_at=timestamp,
            )
            .on_conflict_do_nothing(index_elements=["order_id", "status"])
        )
        db.execute(stmt)
        return

    try:
        with db.begin_nested():
            db.add(
                OrderStatusHistory(
                    order_id=order_id,
                    status=status_value,
                    reason=reason,
                    created_at=timestamp,
                )
            )
            db.flush()
    except IntegrityError:
        # Duplicate (order_id, status) event already recorded.
        return


def _sync_order_status(
    db: Session,
    order: Order,
    *,
    now: datetime,
    thresholds: dict[str, int],
) -> bool:
    """Advance persisted order status and missing intermediate events forward-only."""
    if order.status in TERMINAL_STATUSES:
        return False

    placed_utc = ensure_utc(order.created_at)
    now_utc = ensure_utc(now)
    target = compute_simulated_status(placed_utc, now_utc, order.status, thresholds=thresholds)
    if target == order.status:
        return False

    for stage in missing_intermediate_statuses(order.status, target):
        stage_time = min(now_utc, placed_utc + timedelta(seconds=thresholds[stage]))
        _record_history_idempotent(
            db,
            order.id,
            stage,
            occurred_at=stage_time,
        )

    order.status = target
    db.flush()
    return True


def _load_owned_order(db: Session, order_id: UUID, user_id: UUID, *, for_update: bool) -> Order:
    """Fetch an order strictly scoped to authenticated owner; optionally row-lock on PG."""
    stmt = (
        select(Order)
        .where(Order.id == order_id, Order.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    bind = db.get_bind()
    if for_update and bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    order = db.scalar(stmt)
    if order is None:
        # Identical 404 prevents leaking whether another user owns this UUID.
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message="Order not found.",
        )
    return order


def _resolve_now(db: Session, override_now: datetime | None) -> datetime:
    return ensure_utc(override_now) if override_now is not None else get_database_now(db)


def _compute_estimate(
    db: Session,
    order: Order,
    restaurant: Restaurant,
    items: list[OrderItem],
    user: AuthenticatedUser,
    *,
    now: datetime,
) -> OrderEstimateInfo:
    """Use stored checkout ETA snapshot when available; fall back dynamically for legacy rows."""
    stored_fallback = (
        bool(order.delivery_uses_fallback)
        if order.delivery_uses_fallback is not None
        else (user.profile.lat is None or user.profile.lng is None)
    )
    if order.status == "CANCELLED":
        return OrderEstimateInfo(
            estimated_eta_minutes=order.estimated_eta_minutes,
            eta_remaining_minutes=0,
            estimated_delivery_at=None,
            uses_city_fallback=stored_fallback,
            note="Order was cancelled.",
        )

    if order.estimated_eta_minutes is not None:
        total_eta_min = order.estimated_eta_minutes
        used_fallback = stored_fallback
        note = (
            "Snapshot estimate captured at checkout using city fallback coordinates."
            if used_fallback
            else "Snapshot estimate captured at checkout using saved profile coordinates."
        )
    else:
        target_coord, used_fallback = destination(
            restaurant.city,
            user.profile.lat,
            user.profile.lng,
        )
        dish_ids = [item.dish_id for item in items]
        prep_rows = (
            db.scalars(select(Dish.prep_minutes).where(Dish.id.in_(dish_ids))).all()
            if dish_ids
            else []
        )
        if not prep_rows:
            return OrderEstimateInfo(
                estimated_eta_minutes=None,
                eta_remaining_minutes=0,
                estimated_delivery_at=None,
                uses_city_fallback=used_fallback,
                note="Estimated prep time unavailable.",
            )

        total_qty = sum(item.quantity for item in items)
        batch_prep = max(prep_rows) + min(20, 2 * max(0, total_qty - 1))
        dist_km = road_km(
            CityCoordinate(float(restaurant.lat), float(restaurant.lng)), target_coord
        )
        total_eta_min = batch_prep + delivery_minutes(dist_km)
        note = (
            "Simulated estimate (legacy order) using city fallback coordinates."
            if used_fallback
            else "Simulated estimate (legacy order) using saved profile coordinates."
        )

    placed_utc = ensure_utc(order.created_at)
    eta_at = placed_utc + timedelta(minutes=total_eta_min)

    if order.status == "DELIVERED":
        remaining = 0
    else:
        remaining_seconds = (eta_at - ensure_utc(now)).total_seconds()
        remaining = max(0, math.ceil(remaining_seconds / 60))

    return OrderEstimateInfo(
        estimated_eta_minutes=total_eta_min,
        eta_remaining_minutes=remaining,
        estimated_delivery_at=eta_at,
        uses_city_fallback=used_fallback,
        note=note,
    )


def _build_timeline(db: Session, order_id: UUID) -> list[OrderStatusEvent]:
    events = db.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order_id)
    ).all()
    ordered = sorted(
        events,
        key=lambda ev: (TIMELINE_SORT_RANK.get(ev.status, 99), ensure_utc(ev.created_at)),
    )
    return [
        OrderStatusEvent(
            status=ev.status,  # type: ignore[arg-type]
            occurred_at=ensure_utc(ev.created_at),
            reason=ev.reason,
        )
        for ev in ordered
    ]


def _restaurant_summary(restaurant: Restaurant) -> OrderRestaurantSummary:
    return OrderRestaurantSummary(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
    )


def list_orders(
    db: Session,
    user: AuthenticatedUser,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> OrderListResponse:
    """List all orders belonging to the authenticated user, advancing active statuses lazily."""
    thresholds = stage_thresholds_seconds()
    orders = db.scalars(
        select(Order)
        .where(Order.user_id == user.user_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
    ).all()
    if not orders:
        return OrderListResponse(orders=[], total=0)

    effective_now = _resolve_now(db, now)
    changed = False
    for order in orders:
        if order.status in TERMINAL_STATUSES:
            continue
        # Only acquire a row lock when elapsed time actually advances this active order.
        predicted = compute_simulated_status(
            ensure_utc(order.created_at), effective_now, order.status, thresholds=thresholds
        )
        if predicted == order.status:
            continue
        locked = _load_owned_order(db, order.id, user.user_id, for_update=True)
        post_lock_now = _resolve_now(db, now)
        if _sync_order_status(db, locked, now=post_lock_now, thresholds=thresholds):
            changed = True
        order.status = locked.status
        effective_now = post_lock_now

    if changed and commit:
        db.commit()

    restaurant_ids = {order.restaurant_id for order in orders}
    restaurants = {
        shop.id: shop
        for shop in db.scalars(select(Restaurant).where(Restaurant.id.in_(restaurant_ids))).all()
    }
    order_ids = [order.id for order in orders]
    item_counts: dict[UUID, int] = {}
    items_preview_map: dict[UUID, list[OrderItemPreview]] = {}
    for row in db.scalars(
        select(OrderItem)
        .where(OrderItem.order_id.in_(order_ids))
        .order_by(OrderItem.order_id, OrderItem.dish_id)
    ).all():
        item_counts[row.order_id] = item_counts.get(row.order_id, 0) + row.quantity
        items_preview_map.setdefault(row.order_id, []).append(
            OrderItemPreview(dish_name=row.dish_name, quantity=row.quantity)
        )

    summaries: list[OrderSummary] = []
    for order in orders:
        placed_utc = ensure_utc(order.created_at)
        est_eta = order.estimated_eta_minutes
        if est_eta is not None:
            if order.status in TERMINAL_STATUSES:
                eta_rem: int | None = 0
            else:
                rem_sec = (placed_utc + timedelta(minutes=est_eta) - effective_now).total_seconds()
                eta_rem = max(0, math.ceil(rem_sec / 60))
        else:
            eta_rem = None

        summaries.append(
            OrderSummary(
                order_id=order.id,
                restaurant=_restaurant_summary(restaurants[order.restaurant_id]),
                status=order.status,  # type: ignore[arg-type]
                is_terminal=order.status in TERMINAL_STATUSES,
                can_cancel=order.status in CANCELLABLE_STATUSES,
                item_count=item_counts.get(order.id, 0),
                items_preview=items_preview_map.get(order.id, []),
                estimated_eta_minutes=est_eta,
                eta_remaining_minutes=eta_rem,
                total=Decimal(order.total),
                placed_at=placed_utc,
                cancelled_at=ensure_utc(order.cancelled_at) if order.cancelled_at else None,
            )
        )
    return OrderListResponse(orders=summaries, total=len(summaries))


def track_order(
    db: Session,
    user: AuthenticatedUser,
    order_id: str | UUID,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> TrackOrderResult:
    """Retrieve and lazily advance an authenticated user's order tracking snapshot."""
    parsed_id = parse_order_id(order_id)
    thresholds = stage_thresholds_seconds()

    order = _load_owned_order(db, parsed_id, user.user_id, for_update=True)
    # Read database clock *after* acquiring row lock on PostgreSQL.
    effective_now = _resolve_now(db, now)
    changed = _sync_order_status(db, order, now=effective_now, thresholds=thresholds)
    if changed and commit:
        db.commit()

    restaurant = db.get(Restaurant, order.restaurant_id)
    if restaurant is None:
        raise AppError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="RESTAURANT_MISSING",
            message="Order restaurant metadata is unavailable.",
        )

    items = db.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.dish_id)
    ).all()
    item_snapshots = [
        OrderItemSnapshot(
            dish_id=item.dish_id,
            restaurant_id=item.restaurant_id,
            dish_name=item.dish_name,
            unit_price=Decimal(item.unit_price),
            quantity=item.quantity,
            line_total=Decimal(item.unit_price) * item.quantity,
        )
        for item in items
    ]
    estimate = _compute_estimate(db, order, restaurant, list(items), user, now=effective_now)
    timeline = _build_timeline(db, order.id)

    return TrackOrderResult(
        order_id=order.id,
        restaurant=_restaurant_summary(restaurant),
        status=order.status,  # type: ignore[arg-type]
        is_terminal=order.status in TERMINAL_STATUSES,
        can_cancel=order.status in CANCELLABLE_STATUSES,
        delivery_address=order.delivery_address,
        delivery_lat=order.delivery_lat,
        delivery_lng=order.delivery_lng,
        delivery_uses_fallback=order.delivery_uses_fallback,
        special_instructions=order.special_instructions,
        preferences_snapshot=order.preferences_snapshot,
        items=item_snapshots,
        subtotal=Decimal(order.subtotal),
        delivery_fee=Decimal(order.delivery_fee),
        platform_fee=Decimal(order.platform_fee),
        tax=Decimal(order.tax),
        total=Decimal(order.total),
        extra_approval_confirmed=order.extra_approval_confirmed,
        placed_at=ensure_utc(order.created_at),
        cancelled_at=ensure_utc(order.cancelled_at) if order.cancelled_at else None,
        estimate=estimate,
        timeline=timeline,
    )


def cancel_order(
    db: Session,
    user: AuthenticatedUser,
    order_id: str | UUID,
    *,
    reason: str | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> CancelOrderResult:
    """Atomically cancel an eligible order (PLACED or ACCEPTED only) keeping CANCELLED terminal."""
    parsed_id = parse_order_id(order_id)
    thresholds = stage_thresholds_seconds()

    order = _load_owned_order(db, parsed_id, user.user_id, for_update=True)
    # Always evaluate current DB wall-clock *after* lock acquisition before checking eligibility.
    effective_now = _resolve_now(db, now)

    if order.status == "CANCELLED":
        existing_event = db.scalar(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == order.id,
                OrderStatusHistory.status == "CANCELLED",
            )
        )
        cancelled_at = ensure_utc(order.cancelled_at or effective_now)
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="ALREADY_CANCELLED",
            message="Order is already cancelled.",
            details={
                "order_id": str(order.id),
                "status": "CANCELLED",
                "cancelled_at": cancelled_at.isoformat(),
                "already_cancelled": True,
                "reason": existing_event.reason if existing_event else None,
                "refund_note": SIMULATED_REFUND_NOTE,
            },
        )

    progressed = _sync_order_status(db, order, now=effective_now, thresholds=thresholds)
    if order.status not in CANCELLABLE_STATUSES:
        if progressed and commit:
            db.commit()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CANCELLATION_NOT_ELIGIBLE",
            message=(
                f"Order cannot be cancelled in status '{order.status}'. "
                "Cancellation is allowed only while PLACED or ACCEPTED."
            ),
            details={"order_id": str(order.id), "status": order.status},
        )

    clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None
    order.status = "CANCELLED"
    order.cancelled_at = effective_now
    _record_history_idempotent(
        db,
        order.id,
        "CANCELLED",
        occurred_at=effective_now,
        reason=clean_reason,
    )
    db.flush()
    if commit:
        db.commit()

    return CancelOrderResult(
        order_id=order.id,
        status="CANCELLED",
        cancelled_at=effective_now,
        already_cancelled=False,
        reason=clean_reason,
        refund_note=SIMULATED_REFUND_NOTE,
    )
