"""Add chat_request_idempotency table for durable per-user client_request_id deduplication."""

import sqlalchemy as sa
from alembic import op

revision = "0004_chat_request_idempotency"
down_revision = "0003_agent_conversations"
branch_labels = None
depends_on = None

CHAT_REQUEST_STATUSES = "status IN ('in_progress','completed','failed_uncertain','failed_safe')"


def upgrade() -> None:
    op.create_table(
        "chat_request_idempotency",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("attempt_token", sa.Uuid(), nullable=True),
        sa.Column("wrote_mutation", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("response_events_json", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(request_hash)=64",
            name=op.f("ck_chat_request_idempotency_hash_len"),
        ),
        sa.CheckConstraint(
            CHAT_REQUEST_STATUSES,
            name=op.f("ck_chat_request_idempotency_status"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["chat_sessions.id"],
            name=op.f("fk_chat_request_idempotency_conversation_id_chat_sessions"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_chat_request_idempotency_user_id_users"),
        ),
        sa.PrimaryKeyConstraint(
            "user_id",
            "client_request_id",
            name=op.f("pk_chat_request_idempotency"),
        ),
    )
    op.create_index(
        op.f("ix_chat_request_idempotency_conversation_id"),
        "chat_request_idempotency",
        ["conversation_id"],
    )
    op.create_index(
        op.f("ix_chat_request_idempotency_expires_at"),
        "chat_request_idempotency",
        ["expires_at"],
    )
    op.create_index(
        op.f("ix_chat_request_idempotency_lease_expires_at"),
        "chat_request_idempotency",
        ["lease_expires_at"],
    )


def downgrade() -> None:
    raise RuntimeError("Schema migrations are forward-only to preserve application data.")
