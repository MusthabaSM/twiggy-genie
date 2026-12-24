"""Authenticated REST endpoints for order history, tracking, and cancellation."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, status
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, get_current_user
from app.db.session import get_db
from app.schemas.orders import (
    CancelOrderRequest,
    CancelOrderResult,
    OrderListResponse,
    TrackOrderResult,
)
from app.services.orders import cancel_order, list_orders, track_order

router = APIRouter(prefix="/api", tags=["orders"])


@router.get(
    "/orders",
    response_model=OrderListResponse,
    status_code=status.HTTP_200_OK,
    summary="List authenticated user's orders",
)
def get_orders(
    auth_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OrderListResponse:
    return list_orders(db, auth_user)


@router.get(
    "/orders/{order_id}",
    response_model=TrackOrderResult,
    status_code=status.HTTP_200_OK,
    summary="Track an authenticated user's order",
)
def get_order_tracking(
    order_id: str,
    auth_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> TrackOrderResult:
    return track_order(db, auth_user, order_id)


@router.post(
    "/orders/{order_id}/cancel",
    response_model=CancelOrderResult,
    status_code=status.HTTP_200_OK,
    summary="Cancel an eligible order (PLACED or ACCEPTED only)",
)
def post_cancel_order(
    order_id: str,
    payload: CancelOrderRequest | None = Body(default=None),  # noqa: B008
    auth_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CancelOrderResult:
    return cancel_order(
        db,
        auth_user,
        order_id,
        reason=payload.reason if payload is not None else None,
    )
