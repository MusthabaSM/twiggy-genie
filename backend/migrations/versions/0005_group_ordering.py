"""Add shared order, participant and contribution tables."""

import sqlalchemy as sa
from alembic import op

revision = "0005_group_ordering"
down_revision = "0004_chat_request_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shared_orders",
        sa.Column("id", sa.Uuid(), nullable=False, primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("host_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("cart_id", sa.Uuid(), sa.ForeignKey("carts.id"), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.String(4), sa.ForeignKey("restaurants.id"), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("invite_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("imported_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("id", "restaurant_id"),
        sa.CheckConstraint("version > 0 AND cart_version > 0", name="versions"),
        sa.CheckConstraint("length(invite_digest) = 64", name="invite_digest"),
    )
    op.create_index("ix_shared_orders_host_id", "shared_orders", ["host_id"])
    op.create_table(
        "shared_order_members",
        sa.Column("group_id", sa.Uuid(), sa.ForeignKey("shared_orders.id"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.UniqueConstraint("group_id", "slot"),
        sa.CheckConstraint("slot BETWEEN 0 AND 12", name="slot"),
    )
    op.create_index("ix_shared_order_members_user_id", "shared_order_members", ["user_id"])
    op.create_table(
        "shared_order_lines",
        sa.Column("group_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("dish_id", sa.String(5), primary_key=True),
        sa.Column("restaurant_id", sa.String(4), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(14, 2), nullable=False),
        sa.ForeignKeyConstraint(
            ("group_id", "user_id"),
            ("shared_order_members.group_id", "shared_order_members.user_id"),
        ),
        sa.ForeignKeyConstraint(
            ("group_id", "restaurant_id"), ("shared_orders.id", "shared_orders.restaurant_id")
        ),
        sa.ForeignKeyConstraint(
            ("dish_id", "restaurant_id"), ("dishes.id", "dishes.restaurant_id")
        ),
        sa.CheckConstraint("quantity BETWEEN 1 AND 50", name="quantity"),
        sa.CheckConstraint("unit_price > 0", name="price"),
    )


def downgrade() -> None:
    raise RuntimeError("Group ordering is forward-only. Use a backup for schema recovery.")
