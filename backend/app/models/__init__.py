"""Relational schema for identity, catalogue and simulated checkout."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, Numeric, String, Text, func
from sqlalchemy import CheckConstraint as Check
from sqlalchemy import ForeignKey as FK
from sqlalchemy import ForeignKeyConstraint as Composite
from sqlalchemy import UniqueConstraint as Unique
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column as col

from app.db.base import Base
from app.models import group_order as group_order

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


CHAT_STATES = (
    "state IN ('IDLE','DISCOVERING','AWAITING_CLARIFICATION','AWAITING_SELECTION',"
    "'CART_ACTIVE','AWAITING_CONFIRMATION','AWAITING_EXTRA_APPROVAL','ORDER_PLACED','TRACKING')"
)


class ChatSession(Entity, Base):
    """Serverless-safe persistent Genie conversation state and encrypted approval vault."""

    __tablename__ = "chat_sessions"
    user_id: Mapped[UUID] = col(FK("users.id"), index=True)
    title: Mapped[str | None] = col(String(120))
    state: Mapped[str] = col(String(32), server_default="IDLE")
    version: Mapped[int] = col(Integer, server_default="1")
    active_turn_id: Mapped[UUID | None]
    turn_lease_expires_at: Mapped[datetime | None] = col(TIME)
    active_order_id: Mapped[UUID | None] = col(FK("orders.id"))
    last_cart_version: Mapped[int | None] = col(Integer)
    constraints_json: Mapped[dict[str, Any] | None] = col(JSON)
    display_context_json: Mapped[dict[str, Any] | None] = col(JSON)
    pending_clarification_json: Mapped[dict[str, Any] | None] = col(JSON)
    # Encrypted confirmation vault (Fernet with AGENT_APPROVAL_KEY); never sent to LLM or UI.
    pending_preview_ref: Mapped[UUID | None] = col(unique=True)
    pending_confirmation_id_enc: Mapped[str | None] = col(Text)
    pending_extra_approval_token_enc: Mapped[str | None] = col(Text)
    pending_cart_version: Mapped[int | None] = col(Integer)
    pending_total: Mapped[Decimal | None] = col(MONEY)
    pending_delivery_address: Mapped[str | None] = col(Text)
    pending_restaurant_id: Mapped[str | None] = col(String(4))
    pending_requires_extra_approval: Mapped[bool] = col(Boolean, server_default="false")
    pending_stage: Mapped[str | None] = col(String(32))
    pending_expires_at: Mapped[datetime | None] = col(TIME)
    pending_constraints_hash: Mapped[str | None] = col(String(64))
    expires_at: Mapped[datetime | None] = col(TIME, index=True)
    updated_at: Mapped[datetime] = col(TIME, server_default=func.now(), onupdate=func.now())
    __table_args__ = (
        Check(CHAT_STATES, name="state"),
        Check("version>0", name="version"),
        Check(
            "pending_stage IS NULL OR pending_stage IN ('initial','high_value')",
            name="pending_stage",
        ),
        Check(
            "pending_stage IS NULL OR ("
            "pending_preview_ref IS NOT NULL AND "
            "pending_confirmation_id_enc IS NOT NULL AND "
            "pending_expires_at IS NOT NULL AND "
            "pending_total IS NOT NULL AND pending_total>0)",
            name="pending_binding",
        ),
        Check(
            "pending_constraints_hash IS NULL OR length(pending_constraints_hash)=64",
            name="constraints_hash_len",
        ),
        Index("ix_chat_sessions_user_updated", "user_id", "updated_at"),
    )


class ChatMessage(Entity, Base):
    """Sanitized ordered transcript message for multi-turn reload (zero secrets)."""

    __tablename__ = "chat_messages"
    session_id: Mapped[UUID] = col(FK("chat_sessions.id"), index=True)
    seq: Mapped[int] = col(Integer)
    role: Mapped[str] = col(String(24))
    content: Mapped[str] = col(Text)
    structured_payload: Mapped[dict[str, Any] | None] = col(JSON)
    __table_args__ = (
        Unique("session_id", "seq"),
        Check("seq>=0", name="seq"),
        Check("role IN ('user','assistant','system_notice')", name="role"),
    )


class ToolAuditLog(Entity, Base):
    """Sanitized audit trail and token/latency record for Genie and MCP tool calls."""

    __tablename__ = "tool_audit_logs"
    user_id: Mapped[UUID] = col(FK("users.id"), index=True)
    session_id: Mapped[UUID | None] = col(FK("chat_sessions.id"), index=True)
    turn_id: Mapped[UUID | None]
    source: Mapped[str] = col(String(24))
    tool_name: Mapped[str] = col(String(64))
    ok: Mapped[bool] = col(Boolean)
    error_code: Mapped[str | None] = col(String(64))
    latency_ms: Mapped[int] = col(Integer)
    sanitized_args: Mapped[dict[str, Any] | None] = col(JSON)
    sanitized_summary: Mapped[dict[str, Any] | None] = col(JSON)
    model_id: Mapped[str | None] = col(String(80))
    input_tokens: Mapped[int | None] = col(Integer)
    output_tokens: Mapped[int | None] = col(Integer)
    total_tokens: Mapped[int | None] = col(Integer)
    __table_args__ = (
        Check("source IN ('genie','mcp_external')", name="source"),
        Check("latency_ms>=0", name="latency"),
    )


class LlmQuotaBucket(Base):
    """Shared database-backed LLM request counter safe across serverless instances."""

    __tablename__ = "llm_quota_buckets"
    scope_key: Mapped[str] = col(String(120), primary_key=True)
    window_expires_at: Mapped[datetime] = col(TIME, index=True)
    request_count: Mapped[int] = col(Integer, server_default="0")
    __table_args__ = (Check("request_count>=0", name="nonneg"),)


CHAT_REQUEST_STATUSES = "status IN ('in_progress','completed','failed_uncertain','failed_safe')"


class ChatRequestIdempotency(Base):
    """Durable per-user client_request_id ledger preventing duplicate chat mutations."""

    __tablename__ = "chat_request_idempotency"
    user_id: Mapped[UUID] = col(FK("users.id"), primary_key=True)
    client_request_id: Mapped[str] = col(String(64), primary_key=True)
    request_hash: Mapped[str] = col(String(64))
    conversation_id: Mapped[UUID | None] = col(FK("chat_sessions.id"), index=True)
    status: Mapped[str] = col(String(24))
    attempt_token: Mapped[UUID | None]
    wrote_mutation: Mapped[bool] = col(Boolean, server_default="false")
    response_events_json: Mapped[list[dict[str, Any]] | None] = col(JSON)
    error_code: Mapped[str | None] = col(String(64))
    http_status: Mapped[int | None] = col(Integer)
    lease_expires_at: Mapped[datetime] = col(TIME, index=True)
    created_at: Mapped[datetime] = col(TIME, server_default=func.now())
    updated_at: Mapped[datetime] = col(TIME, server_default=func.now(), onupdate=func.now())
    expires_at: Mapped[datetime] = col(TIME, index=True)
    __table_args__ = (
        Check("length(request_hash)=64", name="hash_len"),
        Check(CHAT_REQUEST_STATUSES, name="status"),
    )
