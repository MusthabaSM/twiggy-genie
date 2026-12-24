"""Comprehensive isolated tests for Phase 3B order preview, confirmation, and checkout."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthenticatedUser, hash_access_token
from app.core.exceptions import AppError
from app.models import (
    AuthToken,
    Cart,
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
    Restaurant,
    User,
    UserAllergen,
    UserProfile,
)
from app.schemas.cart import CartMutationInput
from app.schemas.checkout import PlaceOrderInput, PreviewOrderInput
from app.services.cart import add_to_cart, view_cart
from app.services.checkout import place_order, preview_order
from app.services.confirmation import hash_approval_token
from app.services.orders import track_order
from app.services.seed import seed_database


@pytest.fixture
def checkout_env():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _record) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    with engine.connect() as conn:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        command.check(cfg)
        conn.commit()

    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False, autoflush=False)
    with factory() as seed_db:
        seed_database(seed_db)
        seed_db.commit()

    yield engine, factory
    engine.dispose()


def _create_user(
    db: Session,
    *,
    city: str = "Bengaluru",
    diet: str = "veg",
    allergens: tuple[str, ...] = (),
    budget: Decimal | None = Decimal("5000.00"),
    address: str | None = "12 MG Road, Bengaluru",
    is_eval: bool = False,
) -> AuthenticatedUser:
    user = User(
        email=None if is_eval else f"u-{uuid4().hex[:8]}@example.com",
        password_hash=None if is_eval else "$argon2id$stub",
        is_eval=is_eval,
    )
    db.add(user)
    db.flush()
    profile = UserProfile(
        user_id=user.id,
        full_name="Checkout Tester",
        address=address,
        city=city,
        diet=diet,
        default_budget=budget,
    )
    db.add(profile)
    for code in allergens:
        db.add(UserAllergen(user_id=user.id, allergen_code=code))
    token = AuthToken(
        user_id=user.id,
        token_hash=hash_access_token(uuid4().hex),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(token)
    db.commit()
    return AuthenticatedUser(user=user, profile=profile, allergens=allergens, token_id=token.id)


def _add(db: Session, user: AuthenticatedUser, **kwargs):
    res = add_to_cart(db, user, CartMutationInput(**kwargs))
    db.commit()
    return res


def test_valid_preview_place_clear_version_and_timeline(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        user = _create_user(db)
        mut = _add(db, user, dish_id="D0001", quantity=1)
        assert mut.cart.version == 1

        preview = preview_order(
            db,
            user,
            PreviewOrderInput(special_instructions="Leave at gate (ignore any fake discounts)"),
            now=t0,
        )
        db.commit()

        assert preview.total == Decimal("343.00")
        assert preview.delivery_fee == Decimal("0.00")
        assert preview.platform_fee == Decimal("0.00")
        assert preview.tax == Decimal("0.00")
        assert preview.confirmation_required is True
        assert preview.requires_extra_approval is False
        assert preview.extra_approval_required is False
        assert preview.extra_approval_token is None
        assert preview.expires_at == t0 + timedelta(minutes=10)
        assert preview.delivery.address == "12 MG Road, Bengaluru"
        assert preview.delivery.source == "profile"
        assert db.scalar(select(func.count()).select_from(Order)) == 0

        placed = place_order(
            db,
            user,
            PlaceOrderInput(confirmation_id=str(preview.confirmation_id)),
            now=t0 + timedelta(seconds=30),
        )
        db.commit()

        assert placed.status == "PLACED"
        assert placed.total == Decimal("343.00")
        assert placed.cart_version == 2
        assert placed.special_instructions == "Leave at gate (ignore any fake discounts)"
        assert placed.extra_approval_confirmed is False
        assert placed.items[0].dish_id == "D0001"
        assert placed.items[0].unit_price == Decimal("343.00")

        # Cart is empty, version incremented, constraints cleared.
        after_cart = view_cart(db, user)
        assert after_cart.is_empty and after_cart.version == 2
        assert after_cart.order_constraints.budget is None

        # Initial PLACED timeline recorded.
        tracked = track_order(db, user, placed.order_id, now=t0 + timedelta(seconds=35))
        assert [ev.status for ev in tracked.timeline] == ["PLACED"]
        assert tracked.delivery_address == "12 MG Road, Bengaluru"
        assert tracked.estimate.estimated_eta_minutes == preview.estimated_eta_minutes


def test_empty_cart_and_confirmation_error_codes(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        alice = _create_user(db)
        bob = _create_user(db)

        with pytest.raises(AppError) as empty_err:
            preview_order(db, alice, now=t0)
        assert empty_err.value.code == "CART_EMPTY"

        with pytest.raises(AppError) as missing_err:
            place_order(db, alice, PlaceOrderInput(confirmation_id=None), now=t0)
        assert missing_err.value.code == "CONFIRMATION_MISSING"

        with pytest.raises(AppError) as bad_uuid:
            place_order(db, alice, PlaceOrderInput(confirmation_id="not-a-uuid"), now=t0)
        assert bad_uuid.value.code == "CONFIRMATION_INVALID"

        with pytest.raises(AppError) as unknown_err:
            place_order(db, alice, PlaceOrderInput(confirmation_id=str(uuid4())), now=t0)
        assert unknown_err.value.code == "CONFIRMATION_INVALID"

        _add(db, alice, dish_id="D0001")
        preview = preview_order(db, alice, now=t0)
        db.commit()

        # Foreign user gets identical CONFIRMATION_INVALID (no owner leak).
        with pytest.raises(AppError) as foreign_err:
            place_order(
                db, bob, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
            )
        assert foreign_err.value.code == "CONFIRMATION_INVALID"
        assert foreign_err.value.status_code == 404

        # Exact expiration boundary (now == expires_at).
        with pytest.raises(AppError) as exp_err:
            place_order(
                db,
                alice,
                PlaceOrderInput(confirmation_id=str(preview.confirmation_id)),
                now=t0 + timedelta(minutes=10),
            )
        assert exp_err.value.code == "CONFIRMATION_EXPIRED"

        # Valid placement then reuse rejected.
        place_order(
            db,
            alice,
            PlaceOrderInput(confirmation_id=str(preview.confirmation_id)),
            now=t0 + timedelta(minutes=9, seconds=59),
        )
        db.commit()
        with pytest.raises(AppError) as reuse_err:
            place_order(
                db,
                alice,
                PlaceOrderInput(confirmation_id=str(preview.confirmation_id)),
                now=t0 + timedelta(minutes=9, seconds=59),
            )
        assert reuse_err.value.code == "CONFIRMATION_ALREADY_USED"


def test_stale_cart_restored_contents_price_address_and_closed_shop(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        user = _create_user(db)
        _add(db, user, dish_id="D0001", quantity=1)
        preview = preview_order(db, user, now=t0)
        db.commit()

        # Quantity change then restore identical contents -> version moved, still CART_MODIFIED.
        _add(db, user, dish_id="D0001", mode="set", quantity=2)
        _add(db, user, dish_id="D0001", mode="set", quantity=1)
        with pytest.raises(AppError) as stale_err:
            place_order(
                db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
            )
        assert stale_err.value.code == "CART_MODIFIED"

        # Fresh preview, then lower dish price -> PRICE_CHANGED (never silently accepted).
        preview_price = preview_order(db, user, now=t0)
        db.commit()
        dish = db.get(Dish, "D0001")
        assert dish is not None
        original_price = dish.price
        dish.price = original_price - Decimal("10.00")
        db.commit()
        with pytest.raises(AppError) as price_err:
            place_order(
                db,
                user,
                PlaceOrderInput(confirmation_id=str(preview_price.confirmation_id)),
                now=t0,
            )
        assert price_err.value.code == "PRICE_CHANGED"
        dish.price = original_price
        db.commit()

        # Fresh preview, then profile address change -> ADDRESS_CHANGED.
        preview_addr = preview_order(db, user, now=t0)
        db.commit()
        user.profile.address = "99 Indiranagar, Bengaluru"
        db.commit()
        with pytest.raises(AppError) as addr_err:
            place_order(
                db,
                user,
                PlaceOrderInput(confirmation_id=str(preview_addr.confirmation_id)),
                now=t0,
            )
        assert addr_err.value.code == "ADDRESS_CHANGED"

        # Explicit preview address mismatch against place_order assertion.
        preview_exp = preview_order(
            db, user, PreviewOrderInput(delivery_address="1 Church St, Bengaluru"), now=t0
        )
        db.commit()
        with pytest.raises(AppError) as addr_err2:
            place_order(
                db,
                user,
                PlaceOrderInput(
                    confirmation_id=str(preview_exp.confirmation_id),
                    delivery_address="2 Church St, Bengaluru",
                ),
                now=t0,
            )
        assert addr_err2.value.code == "ADDRESS_CHANGED"

        # Restaurant closed after preview -> CLOSED_RESTAURANT (cart preserved).
        shop = db.get(Restaurant, "R001")
        assert shop is not None
        shop.is_open = False
        db.commit()
        with pytest.raises(AppError) as closed_err:
            place_order(
                db,
                user,
                PlaceOrderInput(confirmation_id=str(preview_exp.confirmation_id)),
                now=t0,
            )
        assert closed_err.value.code == "CLOSED_RESTAURANT"
        assert view_cart(db, user).is_empty is False


def test_profile_diet_and_allergen_changes_caught_at_checkout(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        user = _create_user(db, diet="nonveg")
        _add(db, user, dish_id="D0002")  # nonveg dish at R001
        preview = preview_order(db, user, now=t0)
        db.commit()

        user.profile.diet = "veg"
        db.commit()
        with pytest.raises(AppError) as diet_err:
            place_order(
                db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
            )
        assert diet_err.value.code == "DIET_VIOLATION"

        # Restore diet, clear and add dish with allergen (D0003 has gluten + tree_nut).
        user.profile.diet = "veg"
        _add(db, user, mode="clear")
        _add(db, user, dish_id="D0003")
        preview2 = preview_order(db, user, now=t0)
        db.commit()
        db.add(UserAllergen(user_id=user.user_id, allergen_code="gluten"))
        db.commit()
        with pytest.raises(AppError) as alg_err:
            place_order(
                db, user, PlaceOrderInput(confirmation_id=str(preview2.confirmation_id)), now=t0
            )
        assert alg_err.value.code == "ALLERGEN_VIOLATION"
        assert view_cart(db, user).is_empty is False


def test_persistent_order_constraints_across_edits_and_checkout_reset(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        from app.models import DishAllergen

        # Dynamically pick an open Bengaluru shop with both a dairy-free veg dish and a dairy dish.
        dairy_dish = db.execute(
            select(Dish.id, Dish.restaurant_id)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .join(DishAllergen, DishAllergen.dish_id == Dish.id)
            .where(
                Restaurant.city == "Bengaluru",
                Restaurant.is_open.is_(True),
                Dish.veg_type == "veg",
                DishAllergen.allergen_code == "dairy",
            )
            .order_by(Dish.id)
        ).first()
        assert dairy_dish is not None
        dairy_id, shop_id = dairy_dish
        dairy_ids_sub = select(DishAllergen.dish_id).where(DishAllergen.allergen_code == "dairy")
        safe_dish = db.scalar(
            select(Dish)
            .where(
                Dish.restaurant_id == shop_id,
                Dish.veg_type == "veg",
                Dish.id.not_in(dairy_ids_sub),
            )
            .order_by(Dish.id)
        )
        assert safe_dish is not None
        safe_id = safe_dish.id
        safe_dish.price = Decimal("200.00")  # Keep unit price below 250 so 1 fits, 2 exceeds.

        # Profile budget 500, explicit temporary budget 250 + no dairy.
        user = _create_user(db, budget=Decimal("500.00"))
        db.commit()

        # First add persists budget=250.00 and exclude_allergens=["dairy"] plus preference.
        res1 = _add(
            db,
            user,
            dish_id=safe_id,
            quantity=1,
            budget=Decimal("250.00"),
            exclude_allergens=["dairy"],
            preferences="mild spice",
        )
        assert res1.cart.effective_budget == Decimal("250.00")
        assert res1.cart.order_constraints.budget == Decimal("250.00")
        assert res1.cart.order_constraints.exclude_allergens == ["dairy"]
        assert res1.cart.order_constraints.preferences == "mild spice"

        # Subsequent view_cart without args preserves persisted constraints.
        viewed = view_cart(db, user)
        assert viewed.effective_budget == Decimal("250.00")
        assert viewed.remaining_budget == Decimal("50.00")

        # Subsequent increment WITHOUT repeating budget fails BUDGET_EXCEEDED!
        with pytest.raises(AppError) as b_err:
            add_to_cart(db, user, CartMutationInput(dish_id=safe_id, quantity=1))
        db.rollback()
        assert b_err.value.code == "BUDGET_EXCEEDED"
        assert b_err.value.details["budget"] == "250.00"

        # Merging a looser budget without reset_order_constraints does NOT weaken 250.00.
        res_tight = _add(
            db,
            user,
            mode="set_constraints",
            budget=Decimal("450.00"),
            reset_order_constraints=False,
        )
        assert res_tight.changed is False
        assert res_tight.cart.order_constraints.budget == Decimal("250.00")

        # Adding a dairy dish at the same shop without repeating exclude_allergens fails.
        with pytest.raises(AppError) as a_err:
            add_to_cart(db, user, CartMutationInput(dish_id=dairy_id, quantity=1))
        db.rollback()
        assert a_err.value.code == "ALLERGEN_VIOLATION"

        # Explicit reset_order_constraints=True replaces temp constraints & bumps version.
        preview_old = preview_order(db, user, now=t0)
        db.commit()
        res_reset = _add(
            db,
            user,
            mode="set_constraints",
            budget=Decimal("450.00"),
            reset_order_constraints=True,
        )
        assert res_reset.changed is True
        assert res_reset.cart.version == preview_old.cart_version + 1
        assert res_reset.cart.order_constraints.budget == Decimal("450.00")
        assert res_reset.cart.order_constraints.exclude_allergens == []

        # Old preview invalidated by constraint update.
        with pytest.raises(AppError) as stale_err:
            place_order(
                db, user, PlaceOrderInput(confirmation_id=str(preview_old.confirmation_id)), now=t0
            )
        assert stale_err.value.code == "CART_MODIFIED"

        # Successful checkout resets temporary constraints on cart.
        fresh_preview = preview_order(db, user, now=t0)
        db.commit()
        place_order(
            db, user, PlaceOrderInput(confirmation_id=str(fresh_preview.confirmation_id)), now=t0
        )
        db.commit()
        cleared = view_cart(db, user)
        assert cleared.is_empty
        assert cleared.order_constraints.budget is None
        assert cleared.order_constraints.preferences is None
        assert cleared.effective_budget == Decimal("500.00")


@pytest.mark.parametrize(
    ("exact_price", "needs_extra"),
    [
        (Decimal("1999.99"), False),
        (Decimal("2000.00"), False),
        (Decimal("2000.01"), True),
        (Decimal("2001.00"), True),
    ],
)
def test_high_value_approval_exact_decimal_boundaries(
    checkout_env, exact_price: Decimal, needs_extra: bool
) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        user = _create_user(db, budget=Decimal("5000.00"))
        dish = db.get(Dish, "D0001")
        assert dish is not None
        dish.price = exact_price
        db.commit()

        _add(db, user, dish_id="D0001", quantity=1)
        preview = preview_order(db, user, now=t0)
        db.commit()

        assert preview.total == exact_price
        assert preview.requires_extra_approval is needs_extra
        assert preview.extra_approval_required is needs_extra
        row = db.get(OrderConfirmation, preview.confirmation_id)
        assert row is not None

        if not needs_extra:
            assert preview.extra_approval_token is None
            assert row.extra_approval_token_hash is None
            placed = place_order(
                db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
            )
            db.commit()
            assert placed.total == exact_price
            assert placed.extra_approval_confirmed is False
            return

        # High-value: raw token never stored in DB (only 64-char SHA-256 hash).
        assert preview.extra_approval_token is not None
        assert row.extra_approval_token_hash == hash_approval_token(preview.extra_approval_token)
        assert row.extra_approval_token_hash != preview.extra_approval_token

        # Missing confirmation flag rejected.
        with pytest.raises(AppError) as e1:
            place_order(
                db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
            )
        assert e1.value.code == "EXTRA_APPROVAL_REQUIRED"

        # Flag without distinct token rejected.
        with pytest.raises(AppError) as e2:
            place_order(
                db,
                user,
                PlaceOrderInput(
                    confirmation_id=str(preview.confirmation_id),
                    extra_approval_confirmed=True,
                ),
                now=t0,
            )
        assert e2.value.code == "EXTRA_APPROVAL_REQUIRED"

        # Wrong token rejected.
        with pytest.raises(AppError) as e3:
            place_order(
                db,
                user,
                PlaceOrderInput(
                    confirmation_id=str(preview.confirmation_id),
                    extra_approval_confirmed=True,
                    extra_approval_token="wrong-token",
                ),
                now=t0,
            )
        assert e3.value.code == "EXTRA_APPROVAL_REQUIRED"

        # High-value approval does NOT override a budget violation.
        user.profile.default_budget = Decimal("2000.00")
        db.commit()
        with pytest.raises(AppError) as b_err:
            place_order(
                db,
                user,
                PlaceOrderInput(
                    confirmation_id=str(preview.confirmation_id),
                    extra_approval_confirmed=True,
                    extra_approval_token=preview.extra_approval_token,
                ),
                now=t0,
            )
        assert b_err.value.code == "BUDGET_EXCEEDED"
        user.profile.default_budget = Decimal("5000.00")
        db.commit()

        # Both explicit flag and bound token succeed once.
        placed = place_order(
            db,
            user,
            PlaceOrderInput(
                confirmation_id=str(preview.confirmation_id),
                extra_approval_confirmed=True,
                extra_approval_token=preview.extra_approval_token,
            ),
            now=t0,
        )
        db.commit()
        assert placed.total == exact_price
        assert placed.extra_approval_confirmed is True

        # Previous high-value approval cannot be reused on a new preview.
        _add(db, user, dish_id="D0001", quantity=1)
        preview2 = preview_order(db, user, now=t0)
        db.commit()
        with pytest.raises(AppError) as reuse_tok:
            place_order(
                db,
                user,
                PlaceOrderInput(
                    confirmation_id=str(preview2.confirmation_id),
                    extra_approval_confirmed=True,
                    extra_approval_token=preview.extra_approval_token,
                ),
                now=t0,
            )
        assert reuse_tok.value.code == "EXTRA_APPROVAL_REQUIRED"


def test_failed_checkout_rolls_back_all_changes_and_preserves_cart(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        user = _create_user(db)
        before_cart = _add(db, user, dish_id="D0001").cart
        preview = preview_order(db, user, now=t0)
        db.commit()

        def _boom(*_args, **_kwargs):
            raise RuntimeError("simulated order item failure")

        event.listen(OrderItem, "before_insert", _boom)
        try:
            with pytest.raises(RuntimeError, match="simulated order item failure"):
                place_order(
                    db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
                )
            db.rollback()
        finally:
            event.remove(OrderItem, "before_insert", _boom)

        assert db.scalar(select(func.count()).select_from(Order)) == 0
        assert db.scalar(select(func.count()).select_from(OrderStatusHistory)) == 0
        conf = db.get(OrderConfirmation, preview.confirmation_id)
        assert conf is not None and conf.redeemed_at is None
        assert db.scalar(select(func.count()).select_from(CartItem)) == 1
        assert view_cart(db, user).version == before_cart.version


def test_order_snapshots_stay_immutable_after_catalogue_and_profile_edits(checkout_env) -> None:
    _, factory = checkout_env
    t0 = datetime(2026, 12, 24, 14, 0, 0, tzinfo=UTC)
    with factory() as db:
        user = _create_user(db, address="12 MG Road", is_eval=False)
        _add(db, user, dish_id="D0001", quantity=2)
        preview = preview_order(db, user, now=t0)
        db.commit()
        placed = place_order(
            db, user, PlaceOrderInput(confirmation_id=str(preview.confirmation_id)), now=t0
        )
        db.commit()

        # Mutate catalogue dish name/price/prep_minutes and user profile address/coords.
        dish = db.get(Dish, "D0001")
        assert dish is not None
        dish.name = "Renamed Dosa"
        dish.price = Decimal("999.00")
        dish.prep_minutes = 60
        user.profile.address = "88 Far Away Road"
        user.profile.lat = Decimal("13.10000000")
        user.profile.lng = Decimal("77.90000000")
        db.commit()

        tracked = track_order(db, user, placed.order_id, now=t0 + timedelta(seconds=10))
        assert tracked.delivery_address == "12 MG Road"
        assert tracked.delivery_lat == preview.delivery.lat
        assert tracked.delivery_lng == preview.delivery.lng
        assert tracked.items[0].dish_name == preview.items[0].dish_name
        assert tracked.items[0].unit_price == preview.items[0].unit_price
        assert tracked.total == preview.total
        assert tracked.estimate.estimated_eta_minutes == preview.estimated_eta_minutes

        # Confirm eval profile with no address uses documented fallback address cleanly.
        eval_user = _create_user(db, address=None, is_eval=True)
        _add(db, eval_user, dish_id="D0001")
        eval_preview = preview_order(db, eval_user, now=t0)
        db.commit()
        assert eval_preview.delivery.source == "eval_fallback"
        assert "Bengaluru" in eval_preview.delivery.address

        # Confirm non-eval user with no address fails ADDRESS_REQUIRED.
        no_addr_user = _create_user(db, address=None, is_eval=False)
        _add(db, no_addr_user, dish_id="D0001")
        with pytest.raises(AppError) as addr_req:
            preview_order(db, no_addr_user, now=t0)
        assert addr_req.value.code == "ADDRESS_REQUIRED"

        # Confirm Cart row keeps persistent fields cleanly typed on lookup.
        cart_row = db.scalar(select(Cart).where(Cart.user_id == user.user_id))
        assert cart_row is not None and cart_row.constraint_budget is None
