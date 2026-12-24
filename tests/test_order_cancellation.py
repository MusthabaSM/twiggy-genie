"""Deterministic tests for order cancellation eligibility, terminal state, and immutability."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from test_order_lifecycle import make_isolated_order_session_factory, seed_sample_order

from app.core.exceptions import AppError
from app.models import Order, OrderItem, OrderStatusHistory
from app.services.orders import cancel_order, track_order


@pytest.mark.parametrize(
    ("elapsed_seconds", "expected_prior_status"),
    [(0, "PLACED"), (45, "ACCEPTED")],
)
def test_cancel_allowed_in_placed_and_accepted(
    elapsed_seconds: int, expected_prior_status: str
) -> None:
    placed = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    eng, factory = make_isolated_order_session_factory()
    try:
        with factory() as db:
            auth_user, order = seed_sample_order(db, placed_at=placed)
            oid = order.id
            cancel_time = placed + timedelta(seconds=elapsed_seconds)
            result = cancel_order(db, auth_user, oid, reason="Changed mind", now=cancel_time)
            assert result.status == "CANCELLED"
            assert result.already_cancelled is False
            assert result.cancelled_at == cancel_time
            assert result.reason == "Changed mind"

            # Repeated cancellation returns structured 409 ALREADY_CANCELLED without mutation.
            with pytest.raises(AppError) as exc_info:
                cancel_order(
                    db,
                    auth_user,
                    oid,
                    reason="Second try",
                    now=cancel_time + timedelta(seconds=10),
                )
            assert exc_info.value.status_code == 409
            assert exc_info.value.code == "ALREADY_CANCELLED"
            assert exc_info.value.details is not None
            assert exc_info.value.details["already_cancelled"] is True
            assert exc_info.value.details["cancelled_at"] == cancel_time.isoformat()

            # CANCELLED remains terminal even long past DELIVERED threshold.
            tracked = track_order(db, auth_user, oid, now=placed + timedelta(seconds=999))
            assert tracked.status == "CANCELLED"
            assert tracked.is_terminal is True
            assert tracked.can_cancel is False
            assert tracked.cancelled_at == cancel_time
            assert tracked.estimate.eta_remaining_minutes == 0
            if expected_prior_status == "ACCEPTED":
                assert [ev.status for ev in tracked.timeline] == ["PLACED", "ACCEPTED", "CANCELLED"]
            else:
                assert [ev.status for ev in tracked.timeline] == ["PLACED", "CANCELLED"]

            # OrderItem snapshot & Order totals preserved untouched.
            refreshed = db.get(Order, oid)
            item = db.scalar(select(OrderItem).where(OrderItem.order_id == oid))
            assert refreshed is not None and item is not None
            assert refreshed.total == Decimal("500.00")
            assert item.unit_price == Decimal("250.00")
            assert item.quantity == 2
            assert (
                len(
                    db.scalars(
                        select(OrderStatusHistory).where(
                            OrderStatusHistory.order_id == oid,
                            OrderStatusHistory.status == "CANCELLED",
                        )
                    ).all()
                )
                == 1
            )
    finally:
        eng.dispose()


@pytest.mark.parametrize(
    ("elapsed_seconds", "expected_status"),
    [(90, "PREPARING"), (180, "OUT_FOR_DELIVERY"), (300, "DELIVERED")],
)
def test_cancel_rejected_beyond_accepted_even_when_stored_status_is_stale(
    elapsed_seconds: int, expected_status: str
) -> None:
    placed = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    eng, factory = make_isolated_order_session_factory()
    try:
        with factory() as db:
            auth_user, order = seed_sample_order(db, placed_at=placed)
            oid = order.id
            # Stored DB status is still stale "PLACED" before cancel_order runs.
            assert db.get(Order, oid).status == "PLACED"

            with pytest.raises(AppError) as exc_info:
                cancel_order(db, auth_user, oid, now=placed + timedelta(seconds=elapsed_seconds))
            assert exc_info.value.status_code == 409
            assert exc_info.value.code == "CANCELLATION_NOT_ELIGIBLE"
            assert exc_info.value.details == {"order_id": str(oid), "status": expected_status}

            # Status was cleanly advanced and cancelled_at stayed NULL.
            refreshed = db.get(Order, oid)
            assert refreshed is not None
            assert refreshed.status == expected_status
            assert refreshed.cancelled_at is None
    finally:
        eng.dispose()
