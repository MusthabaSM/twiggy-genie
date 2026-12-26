"""Typed schemas for order lifecycle simulation, tracking, and cancellation."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

OrderStatus = Literal[
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
]


class CancelOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=250)

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class OrderRestaurantSummary(BaseModel):
    """Structured restaurant metadata without untrusted description text."""

    id: str
    name: str
    city: str
    cuisine: str


class OrderItemSnapshot(BaseModel):
    """Immutable historical line snapshot captured at checkout."""

    dish_id: str
    restaurant_id: str
    dish_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class OrderStatusEvent(BaseModel):
    """Persisted lifecycle transition record."""

    status: OrderStatus
    occurred_at: datetime
    reason: str | None = None


class OrderEstimateInfo(BaseModel):
    """Dynamically computed delivery estimate (no schema column added)."""

    estimated_eta_minutes: int | None
    eta_remaining_minutes: int
    estimated_delivery_at: datetime | None
    uses_city_fallback: bool
    note: str | None = None


class OrderItemPreview(BaseModel):
    """Compact immutable dish line preview for order history cards."""

    dish_name: str
    quantity: int


class OrderSummary(BaseModel):
    """Compact summary entry returned by GET /api/orders."""

    order_id: UUID
    restaurant: OrderRestaurantSummary
    status: OrderStatus
    is_terminal: bool
    can_cancel: bool
    item_count: int
    items_preview: list[OrderItemPreview] = Field(default_factory=list)
    estimated_eta_minutes: int | None = None
    eta_remaining_minutes: int | None = None
    total: Decimal
    placed_at: datetime
    cancelled_at: datetime | None = None


class OrderListResponse(BaseModel):
    orders: list[OrderSummary]
    total: int


class TrackOrderResult(BaseModel):
    """Authoritative order tracking payload shared by REST and MCP track_order."""

    order_id: UUID
    restaurant: OrderRestaurantSummary
    status: OrderStatus
    is_terminal: bool
    can_cancel: bool
    delivery_address: str
    delivery_lat: Decimal | None = None
    delivery_lng: Decimal | None = None
    delivery_uses_fallback: bool | None = None
    special_instructions: str | None = None
    preferences_snapshot: str | None = None
    items: list[OrderItemSnapshot]
    subtotal: Decimal
    delivery_fee: Decimal
    platform_fee: Decimal
    tax: Decimal
    total: Decimal
    extra_approval_confirmed: bool
    placed_at: datetime
    cancelled_at: datetime | None = None
    estimate: OrderEstimateInfo
    timeline: list[OrderStatusEvent]


class CancelOrderResult(BaseModel):
    """Cancellation confirmation payload shared by REST and MCP cancel_order."""

    order_id: UUID
    status: Literal["CANCELLED"] = "CANCELLED"
    cancelled_at: datetime
    already_cancelled: bool = False
    reason: str | None = None
    refund_note: str
