"""Persistent shared order preparation, separate from checkout."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SharedOrder(Base):
    __tablename__ = "shared_orders"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    host_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    cart_id: Mapped[UUID] = mapped_column(ForeignKey("carts.id"))
    cart_version: Mapped[int]
    restaurant_id: Mapped[str] = mapped_column(String(4), ForeignKey("restaurants.id"))
    version: Mapped[int] = mapped_column(server_default="1")
    invite_digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    imported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("id", "restaurant_id"),
        CheckConstraint("version > 0 AND cart_version > 0", name="versions"),
        CheckConstraint("length(invite_digest) = 64", name="invite_digest"),
    )


class SharedOrderMember(Base):
    __tablename__ = "shared_order_members"
    group_id: Mapped[UUID] = mapped_column(ForeignKey("shared_orders.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)
    slot: Mapped[int]
    __table_args__ = (
        UniqueConstraint("group_id", "slot"),
        CheckConstraint("slot BETWEEN 0 AND 12", name="slot"),
    )


class SharedOrderLine(Base):
    __tablename__ = "shared_order_lines"
    group_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    dish_id: Mapped[str] = mapped_column(String(5), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[int]
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    __table_args__ = (
        ForeignKeyConstraint(
            ("group_id", "user_id"),
            ("shared_order_members.group_id", "shared_order_members.user_id"),
        ),
        ForeignKeyConstraint(
            ("group_id", "restaurant_id"), ("shared_orders.id", "shared_orders.restaurant_id")
        ),
        ForeignKeyConstraint(("dish_id", "restaurant_id"), ("dishes.id", "dishes.restaurant_id")),
        CheckConstraint("quantity BETWEEN 1 AND 50", name="quantity"),
        CheckConstraint("unit_price > 0", name="price"),
    )
