"""Atomic order preview and checkout services enforcing server-side confirmation guardrails.

Lock order (strictly preserved across cart & checkout):
    Cart -> OrderConfirmation -> Order

Transaction ownership:
- `preview_order` and `place_order` flush writes and NEVER commit.
- Callers own transaction commit/rollback (e.g., `with db.begin():` in MCP handlers,
  explicit `db.commit()` / `db.rollback()` in REST adapters).
- On PostgreSQL, confirmation redemption evaluates a single materialized
  `clock_timestamp()` CTE *after* all cart, confirmation, profile, dish, and
  restaurant locks are acquired, using that exact instant for expiry enforcement,
  `order_confirmations.redeemed_at`, `orders.created_at`, initial `PLACED` history,
  and `carts.updated_at`.
- Raw confirmation IDs and high-value approval tokens are never logged.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser
from app.core.config import settings
from app.core.exceptions import AppError
from app.models import Order, OrderItem, UserAllergen
from app.schemas.cart import CartSnapshot, ViewCartInput
from app.schemas.checkout import (
    PlaceOrderInput,
    PlaceOrderResult,
    PreviewDeliveryInfo,
    PreviewOrderInput,
    PreviewOrderItem,
    PreviewOrderResult,
)
from app.schemas.orders import OrderItemSnapshot
from app.services.cart import (
    _apply_constraints_to_cart,
    _merge_order_constraints,
    clear_cart_after_checkout,
    compute_locked_cart_context,
    load_cart_order_constraints,
    lock_cart,
    validate_cart,
)
from app.services.confirmation import (
    build_constraints_snapshot,
    build_items_snapshot,
    create_confirmation,
    generate_approval_token,
    lock_owned_confirmation,
    parse_confirmation_id,
    redeem_confirmation_once,
    resolve_delivery_context,
    verify_approval_token,
)
from app.services.orders import ensure_utc, get_database_now, record_initial_order_status


def _resolve_now(db: Session, override_now: datetime | None) -> datetime:
    return ensure_utc(override_now) if override_now is not None else get_database_now(db)


def _profile_allergens(db: Session, user: AuthenticatedUser) -> list[str]:
    return sorted(
        db.scalars(
            select(UserAllergen.allergen_code).where(UserAllergen.user_id == user.user_id)
        ).all()
    )


def _effective_diet_label(policy_allowed: frozenset[str], jain_required: bool) -> str:
    if jain_required:
        return "jain"
    if policy_allowed == frozenset({"veg"}):
        return "veg"
    if policy_allowed == frozenset({"veg", "egg"}):
        return "eggetarian"
    return "nonveg"


def _approval_prompt(
    *,
    total: Decimal,
    threshold: Decimal,
    requires_extra: bool,
) -> str:
    if requires_extra:
        return (
            f"High-value order: INR {total:.2f} exceeds INR {threshold:.2f}. "
            "Confirm explicitly with the user first, then perform a distinct second approval "
            "and pass extra_approval_confirmed=true plus extra_approval_token to place_order."
        )
    return (
        f"Review total INR {total:.2f} and delivery details with the user. "
        "Wait for explicit approval, then pass confirmation_id to place_order."
    )


def _assert_non_empty_cart(snapshot: CartSnapshot) -> None:
    if snapshot.is_empty or not snapshot.restaurant_id or not snapshot.items:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CART_EMPTY",
            message="Cart is empty. Add items before previewing or placing an order.",
        )


def _assert_items_and_prices_match(
    snapshot: CartSnapshot,
    items_snapshot: list[dict[str, Any]] | None,
    expected_total: Decimal,
) -> None:
    if items_snapshot is not None:
        expected_qty = {row["dish_id"]: int(row["quantity"]) for row in items_snapshot}
        actual_qty = {line.dish_id: line.quantity for line in snapshot.items}
        if actual_qty != expected_qty:
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="CART_MODIFIED",
                message="Cart contents changed after preview. Request a new preview_order.",
            )
        expected_prices = {
            row["dish_id"]: (Decimal(row["unit_price"]), row["dish_name"]) for row in items_snapshot
        }
        for line in snapshot.items:
            exp_price, exp_name = expected_prices[line.dish_id]
            if line.unit_price != exp_price or line.name != exp_name:
                raise AppError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="PRICE_CHANGED",
                    message=(
                        "Item price or name changed after preview. Request a new preview_order."
                    ),
                )
    if snapshot.total != expected_total:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="PRICE_CHANGED",
            message="Order total changed after preview. Request a new preview_order.",
            details={
                "previewed_total": f"{expected_total:.2f}",
                "current_total": f"{snapshot.total:.2f}",
            },
        )


def preview_order(
    db: Session,
    user: AuthenticatedUser,
    input: PreviewOrderInput | None = None,
    *,
    now: datetime | None = None,
) -> PreviewOrderResult:
    """Validate active cart, bind a new confirmation snapshot, and flush without committing."""
    payload = input or PreviewOrderInput()
    cart = lock_cart(db, user)
    if cart is None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CART_EMPTY",
            message="Cart is empty. Add items before previewing an order.",
        )

    existing_order_constraints = load_cart_order_constraints(cart)
    merged_order_constraints = _merge_order_constraints(
        existing_order_constraints,
        budget=payload.budget,
        diet=payload.diet,
        exclude_allergens=payload.exclude_allergens,
        max_eta_minutes=payload.max_eta_minutes,
        preferences=payload.preferences,
        replace=False,
    )
    overlay = ViewCartInput(
        budget=merged_order_constraints.budget,
        diet=merged_order_constraints.diet,
        exclude_allergens=merged_order_constraints.exclude_allergens,
        max_eta_minutes=merged_order_constraints.max_eta_minutes,
        preferences=merged_order_constraints.preferences,
    )

    snapshot, rules, shop, _lines, _dishes = compute_locked_cart_context(
        db, user, cart, overlay=overlay
    )
    _assert_non_empty_cart(snapshot)
    validate_cart(snapshot)
    assert shop is not None
    assert snapshot.eta_minutes is not None

    if merged_order_constraints != existing_order_constraints:
        # Persisting stricter preview constraints atomically bumps Cart.version.
        _apply_constraints_to_cart(cart, merged_order_constraints)
        cart.version += 1
        db.flush()
        snapshot = snapshot.model_copy(update={"version": cart.version})

    address, lat, lng, uses_fallback, source = resolve_delivery_context(
        rules.profile,
        is_eval=user.is_eval,
        explicit_address=payload.delivery_address,
    )
    threshold = settings.extra_approval_threshold_inr
    requires_extra = snapshot.total > threshold
    raw_extra_token: str | None = None
    extra_token_hash: str | None = None
    if requires_extra:
        raw_extra_token, extra_token_hash = generate_approval_token()

    db_now = _resolve_now(db, now)
    items_snap = build_items_snapshot(snapshot)
    constraints_snap = build_constraints_snapshot(
        profile=rules.profile,
        profile_allergens=_profile_allergens(db, user),
        effective_order=merged_order_constraints,
        effective_diet=_effective_diet_label(rules.policy.allowed, rules.policy.jain_required),
        effective_excluded=sorted(rules.policy.excluded),
        effective_budget=snapshot.effective_budget,
        delivery_address=address,
        delivery_lat=lat,
        delivery_lng=lng,
        delivery_source=source,
    )

    confirmation = create_confirmation(
        db,
        user_id=user.user_id,
        cart=cart,
        snapshot=snapshot,
        delivery_address=address,
        delivery_lat=lat,
        delivery_lng=lng,
        delivery_uses_fallback=uses_fallback,
        estimated_eta_minutes=snapshot.eta_minutes,
        special_instructions=payload.special_instructions,
        items_snapshot=items_snap,
        constraints_snapshot=constraints_snap,
        requires_extra_approval=requires_extra,
        extra_approval_token_hash=extra_token_hash,
        created_at=db_now,
        ttl_minutes=settings.confirmation_ttl_minutes,
    )

    preview_items = [
        PreviewOrderItem(
            dish_id=line.dish_id,
            restaurant_id=shop.id,
            dish_name=line.name,
            unit_price=line.unit_price,
            quantity=line.quantity,
            line_total=line.line_total,
        )
        for line in snapshot.items
    ]
    return PreviewOrderResult(
        confirmation_id=confirmation.id,
        expires_at=ensure_utc(confirmation.expires_at),
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=shop.id,
        restaurant_name=shop.name,
        items=preview_items,
        subtotal=snapshot.subtotal,
        delivery_fee=snapshot.delivery_fee,
        platform_fee=snapshot.platform_fee,
        tax=snapshot.tax,
        total=snapshot.total,
        delivery=PreviewDeliveryInfo(
            address=address,
            city=rules.profile.city,
            lat=lat,
            lng=lng,
            uses_city_fallback=uses_fallback,
            source=source,
        ),
        estimated_eta_minutes=snapshot.eta_minutes,
        special_instructions=payload.special_instructions,
        order_constraints=merged_order_constraints,
        effective_budget=snapshot.effective_budget,
        remaining_budget=snapshot.remaining_budget,
        confirmation_required=True,
        requires_extra_approval=requires_extra,
        extra_approval_required=requires_extra,
        extra_approval_threshold=threshold,
        extra_approval_token=raw_extra_token,
        approval_instructions=_approval_prompt(
            total=snapshot.total,
            threshold=threshold,
            requires_extra=requires_extra,
        ),
    )


def place_order(
    db: Session,
    user: AuthenticatedUser,
    input: PlaceOrderInput,
    *,
    now: datetime | None = None,
) -> PlaceOrderResult:
    """Atomically redeem a valid confirmation and place an order. Flushes without committing."""
    confirmation_id = parse_confirmation_id(input.confirmation_id)

    # Lock ordering strictly preserved: Cart -> OrderConfirmation -> Order.
    cart = lock_cart(db, user)
    confirmation = lock_owned_confirmation(db, confirmation_id, user.user_id)

    if confirmation.redeemed_at is not None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CONFIRMATION_ALREADY_USED",
            message="This confirmation ID has already been used.",
        )
    if cart is None:
        # Check expiry against a fresh DB clock before reporting empty cart.
        check_now = _resolve_now(db, now)
        if ensure_utc(confirmation.expires_at) <= check_now:
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="CONFIRMATION_EXPIRED",
                message="This confirmation ID has expired. Request a new preview_order.",
            )
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CART_EMPTY",
            message="Cart is empty. Cannot place an order.",
        )

    # Acquire all remaining validation locks (profile, dishes, restaurant) BEFORE evaluating
    # confirmation expiry so a lock wait cannot invalidate an earlier timestamp check.
    snapshot, rules, shop, lines, _dishes = compute_locked_cart_context(db, user, cart)

    # Fail fast with fresh post-lock wall clock; never reuse this timestamp for redemption.
    post_lock_now = _resolve_now(db, now)
    if ensure_utc(confirmation.expires_at) <= post_lock_now:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CONFIRMATION_EXPIRED",
            message="This confirmation ID has expired. Request a new preview_order.",
        )

    _assert_non_empty_cart(snapshot)
    assert shop is not None

    if (
        cart.id != confirmation.cart_id
        or cart.version != confirmation.cart_version
        or cart.restaurant_id != confirmation.restaurant_id
    ):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CART_MODIFIED",
            message="Cart was modified after preview. Request a new preview_order.",
        )

    # Revalidate live restaurant availability, location, diet, allergens, budget, and ETA deadline.
    validate_cart(snapshot)

    # Ensure exact dish composition, names, unit prices, and payable total remain unchanged.
    _assert_items_and_prices_match(
        snapshot,
        confirmation.items_snapshot,
        Decimal(confirmation.total),
    )

    # Verify delivery address, city, and coordinates match the confirmed preview.
    if (
        input.delivery_address is not None
        and input.delivery_address != confirmation.delivery_address
    ):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="ADDRESS_CHANGED",
            message="Delivery address differs from preview. Request a new preview_order.",
        )
    csnap = confirmation.constraints_snapshot or {}
    saved_source = csnap.get("delivery_address_source") or "profile"
    live_addr, live_lat, live_lng, live_fallback, _ = resolve_delivery_context(
        rules.profile,
        is_eval=user.is_eval,
        explicit_address=confirmation.delivery_address if saved_source == "explicit" else None,
    )
    if (
        live_addr != confirmation.delivery_address
        or (
            confirmation.delivery_lat is not None
            and f"{live_lat:.8f}" != f"{confirmation.delivery_lat:.8f}"
        )
        or (
            confirmation.delivery_lng is not None
            and f"{live_lng:.8f}" != f"{confirmation.delivery_lng:.8f}"
        )
        or (csnap.get("city") is not None and rules.profile.city != csnap["city"])
    ):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="ADDRESS_CHANGED",
            message="Delivery details changed after preview. Request a new preview_order.",
        )

    # Revalidate temporary order constraints snapshot match (prevents silent drift).
    if csnap:
        live_order = snapshot.order_constraints
        expected_order_budget = csnap.get("order_budget")
        live_order_budget = f"{live_order.budget:.2f}" if live_order.budget is not None else None
        if (
            live_order_budget != expected_order_budget
            or live_order.diet != csnap.get("order_diet")
            or sorted(live_order.exclude_allergens) != csnap.get("order_exclude_allergens", [])
            or live_order.max_eta_minutes != csnap.get("order_max_eta_minutes")
            or live_order.preferences != csnap.get("order_preferences")
        ):
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="CART_MODIFIED",
                message="Order constraints changed after preview. Request a new preview_order.",
            )

    # High-value protection (> INR 2000.00): requires BOTH explicit flag and distinct token.
    threshold = settings.extra_approval_threshold_inr
    requires_extra = bool(confirmation.requires_extra_approval or snapshot.total > threshold)
    if requires_extra:
        if not input.extra_approval_confirmed:
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="EXTRA_APPROVAL_REQUIRED",
                message=(
                    f"Order total INR {snapshot.total:.2f} exceeds INR {threshold:.2f} and "
                    "requires explicit second approval."
                ),
                details={
                    "total": f"{snapshot.total:.2f}",
                    "threshold": f"{threshold:.2f}",
                    "requires_extra_approval": True,
                    "required_fields": ["extra_approval_confirmed", "extra_approval_token"],
                },
            )
        if confirmation.extra_approval_token_hash is None:
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="CONFIRMATION_INVALID",
                message="High-value confirmation lacks approval binding. Request a new preview.",
            )
        if not verify_approval_token(
            input.extra_approval_token, confirmation.extra_approval_token_hash
        ):
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="EXTRA_APPROVAL_REQUIRED",
                message=(
                    "A valid distinct extra_approval_token from preview_order is required "
                    f"for orders above INR {threshold:.2f}."
                ),
                details={
                    "total": f"{snapshot.total:.2f}",
                    "threshold": f"{threshold:.2f}",
                    "requires_extra_approval": True,
                    "required_fields": ["extra_approval_confirmed", "extra_approval_token"],
                },
            )

    # Atomic single-use redemption + immutable order snapshot creation.
    effective_eta = (
        confirmation.estimated_eta_minutes
        if confirmation.estimated_eta_minutes is not None
        else snapshot.eta_minutes
    )
    assert effective_eta is not None
    delivery_lat = confirmation.delivery_lat if confirmation.delivery_lat is not None else live_lat
    delivery_lng = confirmation.delivery_lng if confirmation.delivery_lng is not None else live_lng
    delivery_fallback = (
        confirmation.delivery_uses_fallback
        if confirmation.delivery_uses_fallback is not None
        else live_fallback
    )

    # Authoritative atomic redemption evaluates clock_timestamp() inside the SQL statement
    # on PostgreSQL (when test-only `now` is None) and returns that exact timestamp.
    redeemed_at = redeem_confirmation_once(
        db,
        confirmation_id=confirmation.id,
        user_id=user.user_id,
        redeemed_at=ensure_utc(now) if now is not None else None,
    )
    db.expire(confirmation, ["redeemed_at"])

    try:
        order = Order(
            user_id=user.user_id,
            confirmation_id=confirmation.id,
            restaurant_id=shop.id,
            delivery_address=confirmation.delivery_address,
            delivery_lat=delivery_lat,
            delivery_lng=delivery_lng,
            delivery_uses_fallback=delivery_fallback,
            estimated_eta_minutes=effective_eta,
            special_instructions=confirmation.special_instructions,
            preferences_snapshot=snapshot.order_constraints.preferences,
            subtotal=snapshot.subtotal,
            delivery_fee=snapshot.delivery_fee,
            platform_fee=snapshot.platform_fee,
            tax=snapshot.tax,
            total=snapshot.total,
            extra_approval_confirmed=requires_extra,
            status="PLACED",
            created_at=redeemed_at,
        )
        db.add(order)
        db.flush()
    except IntegrityError as exc:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CONFIRMATION_ALREADY_USED",
            message="This confirmation ID has already been redeemed for an order.",
        ) from exc

    order_item_snapshots: list[OrderItemSnapshot] = []
    for line in sorted(snapshot.items, key=lambda item: item.dish_id):
        db.add(
            OrderItem(
                order_id=order.id,
                dish_id=line.dish_id,
                restaurant_id=shop.id,
                dish_name=line.name,
                unit_price=line.unit_price,
                quantity=line.quantity,
            )
        )
        order_item_snapshots.append(
            OrderItemSnapshot(
                dish_id=line.dish_id,
                restaurant_id=shop.id,
                dish_name=line.name,
                unit_price=line.unit_price,
                quantity=line.quantity,
                line_total=line.line_total,
            )
        )
    db.flush()

    record_initial_order_status(db, order, reason=None, occurred_at=redeemed_at)
    clear_cart_after_checkout(db, cart, lines, updated_at=redeemed_at)

    return PlaceOrderResult(
        order_id=order.id,
        status="PLACED",
        restaurant_id=shop.id,
        restaurant_name=shop.name,
        items=order_item_snapshots,
        subtotal=snapshot.subtotal,
        delivery_fee=snapshot.delivery_fee,
        platform_fee=snapshot.platform_fee,
        tax=snapshot.tax,
        total=snapshot.total,
        delivery_address=order.delivery_address,
        delivery_lat=order.delivery_lat,
        delivery_lng=order.delivery_lng,
        delivery_uses_fallback=bool(order.delivery_uses_fallback),
        estimated_eta_minutes=effective_eta,
        special_instructions=order.special_instructions,
        preferences_snapshot=order.preferences_snapshot,
        extra_approval_confirmed=order.extra_approval_confirmed,
        placed_at=ensure_utc(order.created_at),
        cart_version=cart.version,
    )
