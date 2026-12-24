"""Deterministic time-controlled tests for simulated order lifecycle progression."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthenticatedUser, hash_access_token
from app.core.config import Settings
from app.models import (
    AuthToken,
    Cart,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
    Restaurant,
    User,
    UserProfile,
)
from app.services.orders import (
    compute_simulated_status,
    ensure_utc,
    missing_intermediate_statuses,
    record_initial_order_status,
    stage_thresholds_seconds,
    track_order,
)


def make_isolated_order_session_factory(tmp_path: Path | None = None):
    url = (
        f"sqlite:///{(tmp_path / 'orders.db').as_posix()}"
        if tmp_path is not None
        else "sqlite:///:memory:"
    )
    eng = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _enable_fk(dbapi_conn, _record) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    with eng.connect() as conn:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()

    factory = sessionmaker(bind=eng, class_=Session, expire_on_commit=False, autoflush=False)
    return eng, factory


def seed_sample_order(
    db: Session,
    *,
    placed_at: datetime,
    unit_price: Decimal = Decimal("250.00"),
    quantity: int = 2,
    city: str = "Bengaluru",
) -> tuple[AuthenticatedUser, Order]:
    if db.get(Restaurant, "R001") is None:
        db.add(
            Restaurant(
                id="R001",
                name="Dosa Corner",
                city=city,
                cuisine="South Indian",
                description="untrusted text",
                lat=Decimal("12.97160000"),
                lng=Decimal("77.59460000"),
                rating=Decimal("4.5"),
                open_hours="09:00-23:00",
                is_open=True,
                price_band=2,
            )
        )
        db.flush()
    if db.get(Dish, "D0001") is None:
        db.add(
            Dish(
                id="D0001",
                restaurant_id="R001",
                name="Masala Dosa",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                price=unit_price,
                prep_minutes=15,
                rating=Decimal("4.6"),
            )
        )
    db.flush()

    user = User(email=f"u-{uuid4().hex[:8]}@example.com", password_hash="$argon2id$stub")
    db.add(user)
    db.flush()
    profile = UserProfile(
        user_id=user.id,
        full_name="Order Tester",
        address="12 MG Road",
        city=city,
        diet="veg",
        default_budget=Decimal("5000.00"),
    )
    db.add(profile)
    token = AuthToken(
        user_id=user.id,
        token_hash=hash_access_token(uuid4().hex),
        expires_at=placed_at + timedelta(days=1),
    )
    db.add(token)
    cart = Cart(user_id=user.id, restaurant_id="R001", version=1)
    db.add(cart)
    db.flush()

    total = unit_price * quantity
    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_id=cart.id,
        cart_version=1,
        restaurant_id="R001",
        delivery_address="12 MG Road",
        total=total,
        requires_extra_approval=total > Decimal("2000.00"),
        created_at=placed_at - timedelta(seconds=10),
        expires_at=placed_at + timedelta(minutes=10),
        redeemed_at=placed_at,
    )
    db.add(confirmation)
    db.flush()

    order = Order(
        user_id=user.id,
        confirmation_id=confirmation.id,
        restaurant_id="R001",
        delivery_address="12 MG Road",
        subtotal=total,
        delivery_fee=Decimal("0.00"),
        platform_fee=Decimal("0.00"),
        tax=Decimal("0.00"),
        total=total,
        extra_approval_confirmed=total > Decimal("2000.00"),
        status="PLACED",
        created_at=placed_at,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderItem(
            order_id=order.id,
            dish_id="D0001",
            restaurant_id="R001",
            dish_name="Masala Dosa",
            unit_price=unit_price,
            quantity=quantity,
        )
    )
    record_initial_order_status(db, order, occurred_at=placed_at)
    db.commit()
    return AuthenticatedUser(user=user, profile=profile, allergens=(), token_id=token.id), order


@pytest.mark.parametrize(
    ("elapsed_seconds", "expected"),
    [
        (0, "PLACED"),
        (29.999, "PLACED"),
        (30, "ACCEPTED"),
        (89.999, "ACCEPTED"),
        (90, "PREPARING"),
        (179.999, "PREPARING"),
        (180, "OUT_FOR_DELIVERY"),
        (299.999, "OUT_FOR_DELIVERY"),
        (300, "DELIVERED"),
        (3600, "DELIVERED"),
    ],
)
def test_stage_transition_boundaries(elapsed_seconds: float, expected: str) -> None:
    placed = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    now = placed + timedelta(seconds=elapsed_seconds)
    assert compute_simulated_status(placed, now, "PLACED") == expected


def test_step_by_step_and_repeated_tracking_prevent_duplicate_events() -> None:
    placed = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    eng, factory = make_isolated_order_session_factory()
    try:
        with factory() as db:
            auth_user, order = seed_sample_order(db, placed_at=placed)
            oid = order.id

            for secs, expected in [
                (0, "PLACED"),
                (30, "ACCEPTED"),
                (35, "ACCEPTED"),
                (90, "PREPARING"),
                (180, "OUT_FOR_DELIVERY"),
                (300, "DELIVERED"),
                (600, "DELIVERED"),
            ]:
                snap = track_order(db, auth_user, oid, now=placed + timedelta(seconds=secs))
                assert snap.status == expected
                assert snap.is_terminal is (expected == "DELIVERED")
                assert snap.can_cancel is (expected in {"PLACED", "ACCEPTED"})
                if expected == "DELIVERED":
                    assert snap.estimate.eta_remaining_minutes == 0

            assert [ev.status for ev in snap.timeline] == [
                "PLACED",
                "ACCEPTED",
                "PREPARING",
                "OUT_FOR_DELIVERY",
                "DELIVERED",
            ]
            # Confirm zero duplicate rows in DB
            rows = db.scalars(
                select(OrderStatusHistory).where(OrderStatusHistory.order_id == oid)
            ).all()
            assert len(rows) == 5
    finally:
        eng.dispose()


def test_delayed_tracking_records_all_intermediate_events_in_order() -> None:
    placed = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    eng, factory = make_isolated_order_session_factory()
    try:
        with factory() as db:
            auth_user, order = seed_sample_order(db, placed_at=placed)
            snap = track_order(db, auth_user, order.id, now=placed + timedelta(seconds=420))
            assert snap.status == "DELIVERED"
            assert [ev.status for ev in snap.timeline] == [
                "PLACED",
                "ACCEPTED",
                "PREPARING",
                "OUT_FOR_DELIVERY",
                "DELIVERED",
            ]
            # Intermediate timestamps follow configured thresholds deterministically
            thresholds = stage_thresholds_seconds()
            for ev in snap.timeline:
                assert ev.occurred_at == placed + timedelta(seconds=thresholds[ev.status])
    finally:
        eng.dispose()


def test_status_never_regresses_and_handles_naive_and_aware_timezones() -> None:
    placed_utc = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    placed_naive = placed_utc.replace(tzinfo=None)
    assert ensure_utc(placed_naive) == placed_utc
    assert (
        compute_simulated_status(placed_naive, placed_utc + timedelta(seconds=5), "PREPARING")
        == "PREPARING"
    )
    assert (
        compute_simulated_status(placed_utc, placed_utc + timedelta(seconds=1), "DELIVERED")
        == "DELIVERED"
    )
    assert (
        compute_simulated_status(placed_utc, placed_utc + timedelta(seconds=999), "CANCELLED")
        == "CANCELLED"
    )
    assert missing_intermediate_statuses("CANCELLED", "DELIVERED") == []
    assert missing_intermediate_statuses("PLACED", "OUT_FOR_DELIVERY") == [
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
    ]


def test_restart_consistency_across_fresh_engine_and_session(tmp_path: Path) -> None:
    placed = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    eng1, factory1 = make_isolated_order_session_factory(tmp_path)
    with factory1() as db1:
        auth_user, order = seed_sample_order(db1, placed_at=placed)
        oid = order.id
        snap1 = track_order(db1, auth_user, oid, now=placed + timedelta(seconds=95))
        assert snap1.status == "PREPARING"
        uid = auth_user.user_id
    eng1.dispose()

    # Simulate process restart with brand-new engine reading persisted SQLite file.
    eng2 = create_engine(
        f"sqlite:///{(tmp_path / 'orders.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    factory2 = sessionmaker(bind=eng2, class_=Session, expire_on_commit=False)
    try:
        with factory2() as db2:
            user = db2.get(User, uid)
            profile = db2.get(UserProfile, uid)
            token = db2.scalar(select(AuthToken).where(AuthToken.user_id == uid))
            assert user is not None and profile is not None and token is not None
            reloaded = AuthenticatedUser(
                user=user, profile=profile, allergens=(), token_id=token.id
            )
            snap2 = track_order(db2, reloaded, oid, now=placed + timedelta(seconds=190))
            assert snap2.status == "OUT_FOR_DELIVERY"
            assert [ev.status for ev in snap2.timeline] == [
                "PLACED",
                "ACCEPTED",
                "PREPARING",
                "OUT_FOR_DELIVERY",
            ]
    finally:
        eng2.dispose()


def test_stage_threshold_validation_rejects_non_increasing() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        Settings(
            _env_file=None,
            ORDER_STAGE_SECONDS_ACCEPTED=60,
            ORDER_STAGE_SECONDS_PREPARING=60,
            ORDER_STAGE_SECONDS_OUT_FOR_DELIVERY=120,
            ORDER_STAGE_SECONDS_DELIVERED=240,
        )
