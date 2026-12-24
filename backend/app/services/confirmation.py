"""Order confirmation creation, binding snapshots, high-value token hashing, and redemption.

Never logs raw confirmation IDs or high-value second-approval tokens.
Caller owns transaction commit/rollback; helpers flush without committing.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import status
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.core.locations import resolve_coordinates
from app.models import Cart, OrderConfirmation, UserProfile
from app.schemas.cart import CartSnapshot, OrderConstraints
from app.services.orders import ensure_utc, get_database_now

DeliverySource = Literal["explicit", "profile", "eval_fallback"]


def hash_approval_token(raw_token: str) -> str:
    """Return the lowercase 64-character SHA-256 hex digest of a high-value approval token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_approval_token() -> tuple[str, str]:
    """Generate a CSPRNG second-approval token and its SHA-256 storage digest."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_approval_token(raw)


def verify_approval_token(raw_token: str | None, stored_hash: str | None) -> bool:
    """Constant-time verification of a high-value second-approval token against its digest."""
    if not raw_token or not stored_hash:
        return False
    candidate_hash = hash_approval_token(raw_token.strip())
    return hmac.compare_digest(candidate_hash, stored_hash)


def parse_confirmation_id(raw_confirmation_id: str | None) -> UUID:
    """Validate confirmation ID presence and UUID shape without echoing raw input."""
    if raw_confirmation_id is None or not str(raw_confirmation_id).strip():
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="CONFIRMATION_MISSING",
            message="A confirmation_id from preview_order is required before placing an order.",
        )
    try:
        return UUID(str(raw_confirmation_id).strip())
    except (ValueError, AttributeError) as exc:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="CONFIRMATION_INVALID",
            message="Invalid confirmation ID.",
        ) from exc


def resolve_delivery_context(
    profile: UserProfile,
    *,
    is_eval: bool,
    explicit_address: str | None = None,
) -> tuple[str, Decimal, Decimal, bool, DeliverySource]:
    """Resolve delivery address and paired coordinates (with documented eval fallback)."""
    explicit = explicit_address.strip() if explicit_address and explicit_address.strip() else None
    saved = profile.address.strip() if profile.address and profile.address.strip() else None
    if explicit is not None:
        address = explicit
        source: DeliverySource = "explicit"
    elif saved is not None:
        address = saved
        source = "profile"
    elif is_eval:
        address = f"{profile.city} (city-center simulated delivery)"
        source = "eval_fallback"
    else:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="ADDRESS_REQUIRED",
            message="Provide a delivery address or save one in your profile before checkout.",
        )

    lat_float = float(profile.lat) if profile.lat is not None else None
    lng_float = float(profile.lng) if profile.lng is not None else None
    coord, uses_fallback = resolve_coordinates(profile.city, lat_float, lng_float)
    delivery_lat = Decimal(f"{coord.lat:.8f}")
    delivery_lng = Decimal(f"{coord.lng:.8f}")
    return address, delivery_lat, delivery_lng, uses_fallback, source


def build_items_snapshot(snapshot: CartSnapshot) -> list[dict[str, Any]]:
    """Serialize exact sorted cart items using Decimal strings for confirmation binding."""
    return [
        {
            "dish_id": item.dish_id,
            "restaurant_id": snapshot.restaurant_id,
            "dish_name": item.name,
            "unit_price": f"{item.unit_price:.2f}",
            "quantity": item.quantity,
            "line_total": f"{item.line_total:.2f}",
        }
        for item in sorted(snapshot.items, key=lambda line: line.dish_id)
    ]


def build_constraints_snapshot(
    *,
    profile: UserProfile,
    profile_allergens: list[str],
    effective_order: OrderConstraints,
    effective_diet: str,
    effective_excluded: list[str],
    effective_budget: Decimal | None,
    delivery_address: str,
    delivery_lat: Decimal,
    delivery_lng: Decimal,
    delivery_source: DeliverySource,
) -> dict[str, Any]:
    """Capture canonical profile + order constraints + delivery binding at preview time."""
    return {
        "profile_diet": profile.diet,
        "profile_allergens": sorted(profile_allergens),
        "profile_budget": f"{profile.default_budget:.2f}"
        if profile.default_budget is not None
        else None,
        "order_budget": f"{effective_order.budget:.2f}"
        if effective_order.budget is not None
        else None,
        "order_diet": effective_order.diet,
        "order_exclude_allergens": sorted(effective_order.exclude_allergens),
        "order_max_eta_minutes": effective_order.max_eta_minutes,
        "order_preferences": effective_order.preferences,
        "effective_diet": effective_diet,
        "effective_excluded_allergens": sorted(effective_excluded),
        "effective_budget": f"{effective_budget:.2f}" if effective_budget is not None else None,
        "city": profile.city,
        "delivery_address": delivery_address,
        "delivery_lat": f"{delivery_lat:.8f}",
        "delivery_lng": f"{delivery_lng:.8f}",
        "delivery_address_source": delivery_source,
    }


def create_confirmation(
    db: Session,
    *,
    user_id: UUID,
    cart: Cart,
    snapshot: CartSnapshot,
    delivery_address: str,
    delivery_lat: Decimal,
    delivery_lng: Decimal,
    delivery_uses_fallback: bool,
    estimated_eta_minutes: int,
    special_instructions: str | None,
    items_snapshot: list[dict[str, Any]],
    constraints_snapshot: dict[str, Any],
    requires_extra_approval: bool,
    extra_approval_token_hash: str | None,
    created_at: datetime,
    ttl_minutes: int,
) -> OrderConfirmation:
    """Insert a cryptographically random OrderConfirmation inside caller's transaction."""
    created_utc = ensure_utc(created_at)
    expires_utc = created_utc + timedelta(minutes=ttl_minutes)
    confirmation = OrderConfirmation(
        id=uuid4(),
        user_id=user_id,
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=snapshot.restaurant_id,
        delivery_address=delivery_address,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
        delivery_uses_fallback=delivery_uses_fallback,
        estimated_eta_minutes=estimated_eta_minutes,
        special_instructions=special_instructions,
        items_snapshot=items_snapshot,
        constraints_snapshot=constraints_snapshot,
        total=snapshot.total,
        requires_extra_approval=requires_extra_approval,
        extra_approval_token_hash=extra_approval_token_hash,
        created_at=created_utc,
        expires_at=expires_utc,
    )
    db.add(confirmation)
    db.flush()
    return confirmation


def lock_owned_confirmation(
    db: Session,
    confirmation_id: UUID,
    user_id: UUID,
) -> OrderConfirmation:
    """Lock confirmation row scoped to authenticated owner (identical error for foreign/missing)."""
    stmt = (
        select(OrderConfirmation)
        .where(
            OrderConfirmation.id == confirmation_id,
            OrderConfirmation.user_id == user_id,
        )
        .execution_options(populate_existing=True)
    )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    confirmation = db.scalar(stmt)
    if confirmation is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="CONFIRMATION_INVALID",
            message="Confirmation ID is invalid or not available for this account.",
        )
    return confirmation


def redeem_confirmation_once(
    db: Session,
    *,
    confirmation_id: UUID,
    user_id: UUID,
    redeemed_at: datetime | None = None,
) -> datetime:
    """Atomically redeem an unexpired, unredeemed confirmation exactly once.

    On PostgreSQL when ``redeemed_at`` is omitted (all production calls), a single
    materialized ``clock_timestamp()`` CTE evaluates wall-clock time *at redemption*
    and uses that exact instant for both the strict ``expires_at > ts`` predicate and
    the persisted ``redeemed_at`` column. Returns the authoritative redemption timestamp.
    """
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    if dialect_name == "postgresql" and redeemed_at is None:
        # Evaluate clock_timestamp() strictly once inside the atomic UPDATE statement so
        # prior lock waits (cart, confirmation, profile, dish, restaurant) cannot go stale
        # and intra-statement clock advance cannot trip the redeemed_at < expires_at check.
        redeemed_row = db.execute(
            text(
                """
                WITH clk AS MATERIALIZED (SELECT clock_timestamp() AS ts)
                UPDATE order_confirmations
                SET redeemed_at = clk.ts
                FROM clk
                WHERE order_confirmations.id = :confirmation_id
                  AND order_confirmations.user_id = :user_id
                  AND order_confirmations.redeemed_at IS NULL
                  AND order_confirmations.expires_at > clk.ts
                RETURNING order_confirmations.redeemed_at
                """
            ),
            {"confirmation_id": confirmation_id, "user_id": user_id},
        ).scalar_one_or_none()
        if redeemed_row is not None:
            return ensure_utc(redeemed_row)
        check_now = get_database_now(db)
    else:
        effective_redeemed = (
            ensure_utc(redeemed_at) if redeemed_at is not None else get_database_now(db)
        )
        result = db.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.id == confirmation_id,
                OrderConfirmation.user_id == user_id,
                OrderConfirmation.redeemed_at.is_(None),
                OrderConfirmation.expires_at > effective_redeemed,
            )
            .values(redeemed_at=effective_redeemed)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            return effective_redeemed
        check_now = effective_redeemed

    refreshed = db.scalar(
        select(OrderConfirmation)
        .where(
            OrderConfirmation.id == confirmation_id,
            OrderConfirmation.user_id == user_id,
        )
        .execution_options(populate_existing=True)
    )
    if refreshed is not None and refreshed.redeemed_at is not None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CONFIRMATION_ALREADY_USED",
            message="This confirmation ID has already been used.",
        )
    if refreshed is not None and ensure_utc(refreshed.expires_at) <= check_now:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CONFIRMATION_EXPIRED",
            message="This confirmation ID has expired. Request a new preview_order.",
        )
    raise AppError(
        status_code=status.HTTP_409_CONFLICT,
        code="CONFIRMATION_INVALID",
        message="Confirmation could not be redeemed.",
    )
