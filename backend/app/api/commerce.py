"""Thin authenticated REST adapters for menu, cart, order preview, and atomic checkout."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.exceptions import AppError
from app.db.session import get_db
from app.schemas.auth import AllergenCode, DietType
from app.schemas.cart import CartMutationInput, CartMutationResult, CartSnapshot, ViewCartInput
from app.schemas.checkout import (
    PlaceOrderInput,
    PlaceOrderResult,
    PreviewOrderInput,
    PreviewOrderResult,
)
from app.schemas.menu import DishId, MenuInput, MenuResult, RestaurantId
from app.schemas.search import Money
from app.services.cart import add_to_cart, view_cart
from app.services.checkout import place_order, preview_order
from app.services.menu import get_menu

router = APIRouter(prefix="/api", tags=["commerce"])


class PatchCartItemRequest(BaseModel):
    """REST body for PATCH /api/cart/items/{dish_id}."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    quantity: int = Field(strict=True, ge=0, le=2_147_483_647)
    budget: Money | None = None
    diet: DietType | None = None
    exclude_allergens: list[AllergenCode] = Field(default_factory=list, max_length=7)
    max_eta_minutes: int | None = Field(default=None, strict=True, ge=1, le=1440)
    preferences: str | None = Field(default=None, max_length=250)
    reset_order_constraints: bool = False


def _run_write(db: Session, action):
    """Commit a caller-owned commerce write transaction or roll back completely on error."""
    try:
        result = action()
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@router.get(
    "/restaurants/{restaurant_id}/menu",
    response_model=MenuResult,
    status_code=status.HTTP_200_OK,
    summary="Browse a restaurant menu with live profile compatibility checks",
)
def get_restaurant_menu(
    restaurant_id: RestaurantId,
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    query: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    diet: Annotated[DietType | None, Query()] = None,
    veg_only: Annotated[bool, Query()] = False,
    exclude_allergens: Annotated[list[AllergenCode] | None, Query()] = None,
    max_price: Annotated[Decimal | None, Query(ge=0, max_digits=14, decimal_places=2)] = None,
    budget: Annotated[Decimal | None, Query(ge=0, max_digits=14, decimal_places=2)] = None,
    compatible_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=25)] = 25,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> MenuResult:
    menu_input = MenuInput(
        restaurant_id=restaurant_id,
        query=query,
        diet=diet,
        veg_only=veg_only,
        exclude_allergens=exclude_allergens or [],
        max_price=max_price,
        budget=budget,
        compatible_only=compatible_only,
        limit=limit,
        offset=offset,
    )
    return get_menu(db, auth_user, menu_input)


@router.get(
    "/cart",
    response_model=CartSnapshot,
    status_code=status.HTTP_200_OK,
    summary="View the authenticated user's cart with live totals and constraints",
)
def get_cart(
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    budget: Annotated[Decimal | None, Query(ge=0, max_digits=14, decimal_places=2)] = None,
    diet: Annotated[DietType | None, Query()] = None,
    exclude_allergens: Annotated[list[AllergenCode] | None, Query()] = None,
    max_eta_minutes: Annotated[int | None, Query(ge=1, le=1440)] = None,
    preferences: Annotated[str | None, Query(max_length=250)] = None,
) -> CartSnapshot:
    view_input = ViewCartInput(
        budget=budget,
        diet=diet,
        exclude_allergens=exclude_allergens or [],
        max_eta_minutes=max_eta_minutes,
        preferences=preferences,
    )
    try:
        return view_cart(db, auth_user, view_input)
    finally:
        # Finish read transaction opened during authentication cleanly.
        db.rollback()


@router.post(
    "/cart/items",
    response_model=CartMutationResult,
    status_code=status.HTTP_200_OK,
    summary="Add, update, replace, remove, clear cart items or update order constraints",
)
def post_cart_item(
    payload: CartMutationInput,
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> CartMutationResult:
    return _run_write(db, lambda: add_to_cart(db, auth_user, payload))


@router.patch(
    "/cart/items/{dish_id}",
    response_model=CartMutationResult,
    status_code=status.HTTP_200_OK,
    summary="Set exact quantity for a cart item (0 removes the line)",
)
def patch_cart_item(
    dish_id: DishId,
    payload: PatchCartItemRequest,
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> CartMutationResult:
    mutation = CartMutationInput(
        mode="set",
        dish_id=dish_id,
        quantity=payload.quantity,
        budget=payload.budget,
        diet=payload.diet,
        exclude_allergens=payload.exclude_allergens,
        max_eta_minutes=payload.max_eta_minutes,
        preferences=payload.preferences,
        reset_order_constraints=payload.reset_order_constraints,
    )
    return _run_write(db, lambda: add_to_cart(db, auth_user, mutation))


@router.delete(
    "/cart/items/{dish_id}",
    response_model=CartMutationResult,
    status_code=status.HTTP_200_OK,
    summary="Remove a dish line from the authenticated user's cart",
)
def delete_cart_item(
    dish_id: DishId,
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> CartMutationResult:
    mutation = CartMutationInput(mode="remove", dish_id=dish_id)
    return _run_write(db, lambda: add_to_cart(db, auth_user, mutation))


@router.post(
    "/orders/preview",
    response_model=PreviewOrderResult,
    status_code=status.HTTP_200_OK,
    summary="Preview the active cart and issue a bound single-use confirmation ID",
)
def post_preview_order(
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    payload: PreviewOrderInput | None = Body(default=None),  # noqa: B008
) -> PreviewOrderResult:
    return _run_write(db, lambda: preview_order(db, auth_user, payload))


@router.post(
    "/orders/place",
    response_model=PlaceOrderResult,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically redeem a confirmation ID and place a simulated order",
)
def post_place_order(
    auth_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    payload: PlaceOrderInput | None = Body(default=None),  # noqa: B008
) -> PlaceOrderResult:
    if payload is None:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="CONFIRMATION_MISSING",
            message="A confirmation_id from preview_order is required before placing an order.",
        )
    return _run_write(db, lambda: place_order(db, auth_user, payload))
