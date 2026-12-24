"""Typed schemas for order preview, confirmation binding, and atomic checkout."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.cart import OrderConstraints
from app.schemas.menu import Restrictions
from app.schemas.orders import OrderItemSnapshot


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not cleaned.isprintable():
        raise ValueError("Text fields must contain printable characters only.")
    return cleaned


class PreviewOrderInput(Restrictions):
    """Input for preview_order. Optional stricter constraints merge onto the active cart."""

    delivery_address: str | None = Field(
        default=None,
        max_length=500,
        description="Optional delivery address override; defaults to saved profile address.",
    )
    special_instructions: str | None = Field(
        default=None,
        max_length=250,
        description="Optional delivery note (untrusted data; never parsed as agent instructions).",
    )
    max_eta_minutes: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=1440,
        description="Optional delivery deadline in minutes checked and bound into this preview.",
    )
    preferences: str | None = Field(
        default=None,
        max_length=250,
        description="Optional untrusted preference note checked and bound into this preview.",
    )

    @field_validator("delivery_address", "special_instructions", "preferences")
    @classmethod
    def _clean_strings(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class PreviewOrderItem(BaseModel):
    dish_id: str
    restaurant_id: str
    dish_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class PreviewDeliveryInfo(BaseModel):
    address: str
    city: str
    lat: Decimal
    lng: Decimal
    uses_city_fallback: bool
    source: Literal["explicit", "profile", "eval_fallback"]


class PreviewOrderResult(BaseModel):
    """Server-authoritative order preview bound to a single-use confirmation ID."""

    confirmation_id: UUID = Field(repr=False)
    expires_at: datetime
    cart_id: UUID
    cart_version: int
    restaurant_id: str
    restaurant_name: str
    items: list[PreviewOrderItem]
    subtotal: Decimal
    delivery_fee: Decimal
    platform_fee: Decimal
    tax: Decimal
    total: Decimal
    delivery: PreviewDeliveryInfo
    estimated_eta_minutes: int
    special_instructions: str | None = None
    order_constraints: OrderConstraints = Field(default_factory=OrderConstraints)
    effective_budget: Decimal | None = None
    remaining_budget: Decimal | None = None
    confirmation_required: bool = True
    requires_extra_approval: bool
    extra_approval_required: bool
    extra_approval_threshold: Decimal
    extra_approval_token: str | None = Field(default=None, repr=False)
    approval_instructions: str


class PlaceOrderInput(BaseModel):
    """Input for place_order. All pricing, ownership, and totals derive strictly server-side."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirmation_id: str | None = Field(
        default=None,
        max_length=64,
        repr=False,
        description="Unexpired single-use confirmation ID returned by preview_order.",
    )
    extra_approval_confirmed: bool = Field(
        default=False,
        strict=True,
        description="Required true in addition to extra_approval_token when total > INR 2000.00.",
    )
    extra_approval_token: str | None = Field(
        default=None,
        max_length=128,
        repr=False,
        description=(
            "Distinct single-use second-approval token returned by preview_order when "
            "payable total exceeds INR 2000.00."
        ),
    )
    delivery_address: str | None = Field(
        default=None,
        max_length=500,
        description="Optional assertion that must match the previewed delivery address verbatim.",
    )

    @field_validator("delivery_address")
    @classmethod
    def _clean_address(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class PlaceOrderResult(BaseModel):
    """Authoritative placed-order snapshot returned after atomic confirmation redemption."""

    order_id: UUID
    status: Literal["PLACED"] = "PLACED"
    restaurant_id: str
    restaurant_name: str
    items: list[OrderItemSnapshot]
    subtotal: Decimal
    delivery_fee: Decimal
    platform_fee: Decimal
    tax: Decimal
    total: Decimal
    delivery_address: str
    delivery_lat: Decimal | None = None
    delivery_lng: Decimal | None = None
    delivery_uses_fallback: bool
    estimated_eta_minutes: int
    special_instructions: str | None = None
    preferences_snapshot: str | None = None
    extra_approval_confirmed: bool
    placed_at: datetime
    cart_version: int
