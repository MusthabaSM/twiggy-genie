"""Add persistent cart constraints, confirmation binding snapshots, and order checkout snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0002_checkout_context"
down_revision = "0001_commerce"
branch_labels = None
depends_on = None


def upgrade() -> None:
    dialect = op.get_bind().dialect.name

    with op.batch_alter_table("carts") as batch_op:
        batch_op.add_column(
            sa.Column("constraint_budget", sa.Numeric(precision=14, scale=2), nullable=True)
        )
        batch_op.add_column(sa.Column("constraint_diet", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("constraint_excluded_allergens", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("constraint_max_eta_minutes", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("constraint_preferences", sa.String(length=250), nullable=True)
        )
        batch_op.create_check_constraint(
            op.f("ck_carts_constraint_budget"),
            "constraint_budget IS NULL OR constraint_budget>=0",
        )
        batch_op.create_check_constraint(
            op.f("ck_carts_constraint_diet"),
            "constraint_diet IS NULL OR constraint_diet IN ('veg','jain','eggetarian','nonveg')",
        )
        batch_op.create_check_constraint(
            op.f("ck_carts_constraint_max_eta"),
            "constraint_max_eta_minutes IS NULL OR constraint_max_eta_minutes>0",
        )

    with op.batch_alter_table("order_confirmations") as batch_op:
        batch_op.add_column(
            sa.Column("delivery_lat", sa.Numeric(precision=11, scale=8), nullable=True)
        )
        batch_op.add_column(
            sa.Column("delivery_lng", sa.Numeric(precision=11, scale=8), nullable=True)
        )
        batch_op.add_column(sa.Column("delivery_uses_fallback", sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column("estimated_eta_minutes", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("items_snapshot", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("constraints_snapshot", sa.JSON(), nullable=True))
        batch_op.add_column(
            sa.Column("extra_approval_token_hash", sa.String(length=64), nullable=True)
        )
        batch_op.create_check_constraint(
            op.f("ck_order_confirmations_delivery_coords"),
            "(delivery_lat IS NULL) = (delivery_lng IS NULL)",
        )
        batch_op.create_check_constraint(
            op.f("ck_order_confirmations_extra_token_len"),
            "extra_approval_token_hash IS NULL OR length(extra_approval_token_hash)=64",
        )

    if dialect == "sqlite":
        # Drop triggers before batch rebuild on orders so Alembic preserves expanded immutability.
        op.execute("DROP TRIGGER IF EXISTS immutable_orders_UPDATE")

    with op.batch_alter_table("orders") as batch_op:
        batch_op.add_column(
            sa.Column("delivery_lat", sa.Numeric(precision=11, scale=8), nullable=True)
        )
        batch_op.add_column(
            sa.Column("delivery_lng", sa.Numeric(precision=11, scale=8), nullable=True)
        )
        batch_op.add_column(sa.Column("delivery_uses_fallback", sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column("estimated_eta_minutes", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("special_instructions", sa.String(length=250), nullable=True))
        batch_op.add_column(sa.Column("preferences_snapshot", sa.String(length=250), nullable=True))
        batch_op.create_check_constraint(
            op.f("ck_orders_delivery_coords"),
            "(delivery_lat IS NULL) = (delivery_lng IS NULL)",
        )

    if dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS immutable_totals ON orders")
        op.execute("""
            CREATE TRIGGER immutable_totals BEFORE UPDATE OF subtotal, delivery_fee,
            platform_fee, tax, total, confirmation_id, user_id, restaurant_id, delivery_address,
            delivery_lat, delivery_lng, delivery_uses_fallback, estimated_eta_minutes,
            special_instructions, preferences_snapshot
            ON orders FOR EACH ROW EXECUTE FUNCTION twiggy_reject_snapshot_change()
        """)
    elif dialect == "sqlite":
        op.execute(
            "CREATE TRIGGER immutable_orders_UPDATE BEFORE UPDATE OF subtotal, delivery_fee, "
            "platform_fee, tax, total, confirmation_id, user_id, restaurant_id, delivery_address, "
            "delivery_lat, delivery_lng, delivery_uses_fallback, estimated_eta_minutes, "
            "special_instructions, preferences_snapshot "
            "ON orders BEGIN SELECT RAISE(ABORT,'immutable order snapshot'); END"
        )


def downgrade() -> None:
    raise RuntimeError("Schema migrations are forward-only to preserve application data.")
