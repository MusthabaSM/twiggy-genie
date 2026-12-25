"""Add chat_sessions, chat_messages, tool_audit_logs, and llm_quota_buckets tables."""

import sqlalchemy as sa
from alembic import op

revision = "0003_agent_conversations"
down_revision = "0002_checkout_context"
branch_labels = None
depends_on = None

CHAT_STATES = (
    "state IN ('IDLE','DISCOVERING','AWAITING_CLARIFICATION','AWAITING_SELECTION',"
    "'CART_ACTIVE','AWAITING_CONFIRMATION','AWAITING_EXTRA_APPROVAL','ORDER_PLACED','TRACKING')"
)


def upgrade() -> None:
    op.create_table(
        "chat_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=True),
        sa.Column("state", sa.String(length=32), server_default="IDLE", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("active_turn_id", sa.Uuid(), nullable=True),
        sa.Column("turn_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active_order_id", sa.Uuid(), nullable=True),
        sa.Column("last_cart_version", sa.Integer(), nullable=True),
        sa.Column("constraints_json", sa.JSON(), nullable=True),
        sa.Column("display_context_json", sa.JSON(), nullable=True),
        sa.Column("pending_clarification_json", sa.JSON(), nullable=True),
        sa.Column("pending_preview_ref", sa.Uuid(), nullable=True),
        sa.Column("pending_confirmation_id_enc", sa.Text(), nullable=True),
        sa.Column("pending_extra_approval_token_enc", sa.Text(), nullable=True),
        sa.Column("pending_cart_version", sa.Integer(), nullable=True),
        sa.Column("pending_total", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("pending_delivery_address", sa.Text(), nullable=True),
        sa.Column("pending_restaurant_id", sa.String(length=4), nullable=True),
        sa.Column(
            "pending_requires_extra_approval",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column("pending_stage", sa.String(length=32), nullable=True),
        sa.Column("pending_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_constraints_hash", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(CHAT_STATES, name=op.f("ck_chat_sessions_state")),
        sa.CheckConstraint("version>0", name=op.f("ck_chat_sessions_version")),
        sa.CheckConstraint(
            "pending_stage IS NULL OR pending_stage IN ('initial','high_value')",
            name=op.f("ck_chat_sessions_pending_stage"),
        ),
        sa.CheckConstraint(
            "pending_stage IS NULL OR ("
            "pending_preview_ref IS NOT NULL AND "
            "pending_confirmation_id_enc IS NOT NULL AND "
            "pending_expires_at IS NOT NULL AND "
            "pending_total IS NOT NULL AND pending_total>0)",
            name=op.f("ck_chat_sessions_pending_binding"),
        ),
        sa.CheckConstraint(
            "pending_constraints_hash IS NULL OR length(pending_constraints_hash)=64",
            name=op.f("ck_chat_sessions_constraints_hash_len"),
        ),
        sa.ForeignKeyConstraint(
            ["active_order_id"],
            ["orders.id"],
            name=op.f("fk_chat_sessions_active_order_id_orders"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_chat_sessions_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_sessions")),
        sa.UniqueConstraint(
            "pending_preview_ref",
            name=op.f("uq_chat_sessions_pending_preview_ref"),
        ),
    )
    op.create_index(op.f("ix_chat_sessions_expires_at"), "chat_sessions", ["expires_at"])
    op.create_index(op.f("ix_chat_sessions_user_id"), "chat_sessions", ["user_id"])
    op.create_index("ix_chat_sessions_user_updated", "chat_sessions", ["user_id", "updated_at"])

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("structured_payload", sa.JSON(), nullable=True),
        sa.CheckConstraint("seq>=0", name=op.f("ck_chat_messages_seq")),
        sa.CheckConstraint(
            "role IN ('user','assistant','system_notice')",
            name=op.f("ck_chat_messages_role"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["chat_sessions.id"],
            name=op.f("fk_chat_messages_session_id_chat_sessions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_messages")),
        sa.UniqueConstraint("session_id", "seq", name=op.f("uq_chat_messages_session_id")),
    )
    op.create_index(op.f("ix_chat_messages_session_id"), "chat_messages", ["session_id"])

    op.create_table(
        "tool_audit_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("turn_id", sa.Uuid(), nullable=True),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("tool_name", sa.String(length=64), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("sanitized_args", sa.JSON(), nullable=True),
        sa.Column("sanitized_summary", sa.JSON(), nullable=True),
        sa.Column("model_id", sa.String(length=80), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "source IN ('genie','mcp_external')",
            name=op.f("ck_tool_audit_logs_source"),
        ),
        sa.CheckConstraint("latency_ms>=0", name=op.f("ck_tool_audit_logs_latency")),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["chat_sessions.id"],
            name=op.f("fk_tool_audit_logs_session_id_chat_sessions"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_tool_audit_logs_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_audit_logs")),
    )
    op.create_index(op.f("ix_tool_audit_logs_session_id"), "tool_audit_logs", ["session_id"])
    op.create_index(op.f("ix_tool_audit_logs_user_id"), "tool_audit_logs", ["user_id"])

    op.create_table(
        "llm_quota_buckets",
        sa.Column("scope_key", sa.String(length=120), nullable=False),
        sa.Column("window_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_count", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint("request_count>=0", name=op.f("ck_llm_quota_buckets_nonneg")),
        sa.PrimaryKeyConstraint("scope_key", name=op.f("pk_llm_quota_buckets")),
    )
    op.create_index(
        op.f("ix_llm_quota_buckets_window_expires_at"),
        "llm_quota_buckets",
        ["window_expires_at"],
    )


def downgrade() -> None:
    raise RuntimeError("Schema migrations are forward-only to preserve application data.")
