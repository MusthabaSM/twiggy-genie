"""Relational schema for identity, catalogue and simulated checkout."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, Index, Integer, Numeric, String, func
from sqlalchemy import CheckConstraint as Check
from sqlalchemy import ForeignKey as FK
from sqlalchemy import ForeignKeyConstraint as Composite
from sqlalchemy import UniqueConstraint as Unique
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column as col

from app.db.base import Base

TIME = DateTime(timezone=True)
MONEY = Numeric(14, 2)
COORD = Numeric(11, 8)
STATUS = "status IN ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED','CANCELLED')"


class Entity:
    id: Mapped[UUID] = col(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = col(TIME, server_default=func.now())


class User(Entity, Base):
    __tablename__ = "users"
    email: Mapped[str | None] = col(unique=True)
    password_hash: Mapped[str | None]
    is_eval: Mapped[bool] = col(server_default="false")
    __table_args__ = (
        Check("is_eval OR (email IS NOT NULL AND password_hash IS NOT NULL)", name="login"),
    )


class AuthToken(Entity, Base):
    __tablename__ = "auth_tokens"
    user_id: Mapped[UUID] = col(FK("users.id"), index=True)
    token_hash: Mapped[str] = col(String(64), unique=True)
    expires_at: Mapped[datetime] = col(TIME)
    revoked_at: Mapped[datetime | None] = col(TIME)
    __table_args__ = (Check("length(token_hash)=64", name="hash_length"),)


class UserProfile(Base):
    __tablename__ = "user_profiles"
    user_id: Mapped[UUID] = col(FK("users.id"), primary_key=True)
    full_name: Mapped[str | None]
    address: Mapped[str | None]
    city: Mapped[str]
    lat: Mapped[Decimal | None] = col(COORD)
    lng: Mapped[Decimal | None] = col(COORD)
    diet: Mapped[str]
    default_budget: Mapped[Decimal | None] = col(MONEY)
    __table_args__ = (
        Check("diet IN ('veg','jain','eggetarian','nonveg')", name="diet"),
        Check("default_budget >= 0", name="budget"),
        Check(
            "(lat IS NULL) = (lng IS NULL) AND lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180",
            name="coordinates",
        ),
    )


class Restaurant(Base):
    __tablename__ = "restaurants"
    id: Mapped[str] = col(String(4), primary_key=True)
    name: Mapped[str]
    city: Mapped[str]
    cuisine: Mapped[str]
    description: Mapped[str]
    lat: Mapped[Decimal] = col(COORD)
    lng: Mapped[Decimal] = col(COORD)
    rating: Mapped[Decimal] = col(Numeric(2, 1))
    open_hours: Mapped[str]
    is_open: Mapped[bool]
    price_band: Mapped[int]
    __table_args__ = (
        Check("length(id)=4 AND id LIKE 'R%'", name="code"),
        Check("rating BETWEEN 0 AND 5", name="rating"),
        Check("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="coordinates"),
        Check("price_band BETWEEN 1 AND 4", name="band"),
        Index("ix_restaurant_search", "city", "cuisine", "is_open", "rating"),
    )


class Dish(Base):
    __tablename__ = "dishes"
    id: Mapped[str] = col(String(5), primary_key=True)
    restaurant_id: Mapped[str] = col(FK("restaurants.id"))
    name: Mapped[str]
    veg_type: Mapped[str]
    jain_friendly: Mapped[bool]
    spice_level: Mapped[int]
    price: Mapped[Decimal] = col(MONEY)
    prep_minutes: Mapped[int]
    rating: Mapped[Decimal] = col(Numeric(2, 1))
    __table_args__ = (
        Unique("id", "restaurant_id"),
        Check("length(id)=5 AND id LIKE 'D%'", name="code"),
        Check("veg_type IN ('veg','egg','nonveg')", name="diet"),
        Check("NOT jain_friendly OR veg_type='veg'", name="jain"),
        Check("price>0 AND prep_minutes>0", name="positive"),
        Check("spice_level BETWEEN 0 AND 5", name="spice"),
        Check("rating BETWEEN 0 AND 5", name="rating"),
        Index("ix_menu", "restaurant_id", "veg_type", "price"),
    )


class Allergen(Base):
    __tablename__ = "allergens"
    code: Mapped[str] = col(primary_key=True)


class DishAllergen(Base):
    __tablename__ = "dish_allergens"
    dish_id: Mapped[str] = col(FK("dishes.id"), primary_key=True)
    allergen_code: Mapped[str] = col(FK("allergens.code"), primary_key=True)


class UserAllergen(Base):
    __tablename__ = "user_allergens"
    user_id: Mapped[UUID] = col(FK("users.id"), primary_key=True)
    allergen_code: Mapped[str] = col(FK("allergens.code"), primary_key=True)


class Cart(Entity, Base):
    __tablename__ = "carts"
    user_id: Mapped[UUID] = col(FK("users.id"), unique=True)
    restaurant_id: Mapped[str | None] = col(FK("restaurants.id"))
    version: Mapped[int] = col(server_default="1")
    constraint_budget: Mapped[Decimal | None] = col(MONEY)
    constraint_diet: Mapped[str | None]
    constraint_excluded_allergens: Mapped[list[str] | None] = col(JSON)
    constraint_max_eta_minutes: Mapped[int | None] = col(Integer)
    constraint_preferences: Mapped[str | None] = col(String(250))
    updated_at: Mapped[datetime] = col(TIME, server_default=func.now(), onupdate=func.now())
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        Unique("id", "user_id", name="uq_cart_owner"),
        Unique("id", "restaurant_id", name="uq_cart_shop"),
        Check("version>0", name="version"),
        Check("constraint_budget IS NULL OR constraint_budget>=0", name="constraint_budget"),
        Check(
            "constraint_diet IS NULL OR constraint_diet IN ('veg','jain','eggetarian','nonveg')",
            name="constraint_diet",
        ),
        Check(
            "constraint_max_eta_minutes IS NULL OR constraint_max_eta_minutes>0",
            name="constraint_max_eta",
        ),
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    cart_id: Mapped[UUID] = col(primary_key=True)
    dish_id: Mapped[str] = col(String(5), primary_key=True)
    restaurant_id: Mapped[str] = col(String(4))
    quantity: Mapped[int]
    __table_args__ = (
        Composite(["cart_id", "restaurant_id"], ["carts.id", "carts.restaurant_id"]),
        Composite(["dish_id", "restaurant_id"], ["dishes.id", "dishes.restaurant_id"]),
        Check("quantity>0", name="quantity"),
    )


class OrderConfirmation(Entity, Base):
    __tablename__ = "order_confirmations"
    user_id: Mapped[UUID]
    cart_id: Mapped[UUID]
    cart_version: Mapped[int]
    restaurant_id: Mapped[str] = col(FK("restaurants.id"))
    delivery_address: Mapped[str]
    delivery_lat: Mapped[Decimal | None] = col(COORD)
    delivery_lng: Mapped[Decimal | None] = col(COORD)
    delivery_uses_fallback: Mapped[bool | None]
    estimated_eta_minutes: Mapped[int | None] = col(Integer)
    special_instructions: Mapped[str | None]
    items_snapshot: Mapped[list[dict[str, Any]] | None] = col(JSON)
    constraints_snapshot: Mapped[dict[str, Any] | None] = col(JSON)
    total: Mapped[Decimal] = col(MONEY)
    requires_extra_approval: Mapped[bool]
    extra_approval_token_hash: Mapped[str | None] = col(String(64))
    expires_at: Mapped[datetime] = col(TIME)
    redeemed_at: Mapped[datetime | None] = col(TIME)
    __table_args__ = (
        Composite(["cart_id", "user_id"], ["carts.id", "carts.user_id"]),
        Unique("id", "user_id", "restaurant_id", "total"),
        Check("total>0 AND cart_version>0", name="positive"),
        Check("requires_extra_approval = (total>2000)", name="threshold"),
        Check(
            "(delivery_lat IS NULL) = (delivery_lng IS NULL)",
            name="delivery_coords",
        ),
        Check(
            "extra_approval_token_hash IS NULL OR length(extra_approval_token_hash)=64",
            name="extra_token_len",
        ),
        Check(
            "expires_at>created_at AND (redeemed_at IS NULL OR "
            "(redeemed_at>=created_at AND redeemed_at<expires_at))",
            name="validity",
        ),
        Index("ix_preview", "cart_id", "cart_version"),
    )


class Order(Entity, Base):
    __tablename__ = "orders"
    user_id: Mapped[UUID] = col(FK("users.id"))
    confirmation_id: Mapped[UUID] = col(unique=True)
    restaurant_id: Mapped[str] = col(FK("restaurants.id"))
    delivery_address: Mapped[str]
    delivery_lat: Mapped[Decimal | None] = col(COORD)
    delivery_lng: Mapped[Decimal | None] = col(COORD)
    delivery_uses_fallback: Mapped[bool | None]
    estimated_eta_minutes: Mapped[int | None] = col(Integer)
    special_instructions: Mapped[str | None] = col(String(250))
    preferences_snapshot: Mapped[str | None] = col(String(250))
    subtotal: Mapped[Decimal] = col(MONEY)
    delivery_fee: Mapped[Decimal] = col(MONEY)
    platform_fee: Mapped[Decimal] = col(MONEY)
    tax: Mapped[Decimal] = col(MONEY)
    total: Mapped[Decimal] = col(MONEY)
    extra_approval_confirmed: Mapped[bool] = col(server_default="false")
    status: Mapped[str] = col(server_default="PLACED")
    cancelled_at: Mapped[datetime | None] = col(TIME)
    __table_args__ = (
        Unique("id", "restaurant_id"),
        Composite(
            ["confirmation_id", "user_id", "restaurant_id", "total"],
            [
                "order_confirmations.id",
                "order_confirmations.user_id",
                "order_confirmations.restaurant_id",
                "order_confirmations.total",
            ],
        ),
        Check(STATUS, name="status"),
        Check("(status='CANCELLED') = (cancelled_at IS NOT NULL)", name="cancelled"),
        Check(
            "(delivery_lat IS NULL) = (delivery_lng IS NULL)",
            name="delivery_coords",
        ),
        Check("subtotal>0 AND delivery_fee>=0 AND platform_fee>=0 AND tax>=0", name="amounts"),
        Check("total=subtotal+delivery_fee+platform_fee+tax", name="total"),
        Check("total<=2000 OR extra_approval_confirmed", name="approval"),
        Index("ix_user_orders", "user_id", "created_at"),
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    order_id: Mapped[UUID] = col(primary_key=True)
    dish_id: Mapped[str] = col(String(5), primary_key=True)
    restaurant_id: Mapped[str] = col(String(4))
    dish_name: Mapped[str]
    unit_price: Mapped[Decimal] = col(MONEY)
    quantity: Mapped[int]
    __table_args__ = (
        Composite(["order_id", "restaurant_id"], ["orders.id", "orders.restaurant_id"]),
        Composite(["dish_id", "restaurant_id"], ["dishes.id", "dishes.restaurant_id"]),
        Check("quantity>0 AND unit_price>0", name="positive"),
    )


class OrderStatusHistory(Entity, Base):
    __tablename__ = "order_status_history"
    order_id: Mapped[UUID] = col(FK("orders.id"))
    status: Mapped[str]
    reason: Mapped[str | None]
    __table_args__ = (
        Check(STATUS, name="status"),
        Unique("order_id", "status"),
        Index("ix_timeline", "order_id", "created_at"),
    )
