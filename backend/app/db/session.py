"""Synchronous SQLAlchemy 2.x engine, session factory, and FastAPI DB dependency."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import normalize_database_url, settings

EXPECTED_CATALOGUE_COUNTS: dict[str, int] = {
    "restaurants": 120,
    "dishes": 3000,
    "allergens": 7,
    "dish_allergens": 3133,
}

REQUIRED_COMMERCE_TABLES: frozenset[str] = frozenset(
    {
        "users",
        "user_profiles",
        "auth_tokens",
        "carts",
        "cart_items",
        "order_confirmations",
        "orders",
        "order_items",
        "order_status_history",
    }
)

REQUIRED_CHAT_TABLES: frozenset[str] = frozenset(
    {
        "chat_sessions",
        "chat_messages",
        "tool_audit_logs",
        "llm_quota_buckets",
        "chat_request_idempotency",
    }
)

REQUIRED_GROUP_TABLES: frozenset[str] = frozenset(
    {"shared_orders", "shared_order_members", "shared_order_lines"}
)
COMPATIBLE_ALEMBIC_REVISIONS: frozenset[str] = frozenset(
    {"0004_chat_request_idempotency", "0005_group_ordering"}
)


def create_db_engine(
    database_url: str,
    *,
    pool_size: int = settings.db_pool_size,
    max_overflow: int = settings.db_max_overflow,
    pool_timeout: int = settings.db_pool_timeout,
    pool_recycle: int = settings.db_pool_recycle,
    pool_pre_ping: bool = settings.db_pool_pre_ping,
    connect_timeout: int = settings.db_connect_timeout,
    echo: bool = settings.db_echo,
) -> Engine:
    """Create a synchronous SQLAlchemy engine configured for psycopg 3 or SQLite tests."""
    normalized_url = normalize_database_url(database_url)
    parsed = make_url(normalized_url)

    kwargs: dict[str, Any] = {"echo": echo}
    if parsed.get_backend_name() == "sqlite":
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs.update(
            {
                "pool_size": pool_size,
                "max_overflow": max_overflow,
                "pool_timeout": pool_timeout,
                "pool_recycle": pool_recycle,
                "pool_pre_ping": pool_pre_ping,
                "connect_args": {"connect_timeout": connect_timeout},
            }
        )

    return create_engine(normalized_url, **kwargs)


engine: Engine = create_db_engine(settings.database_url)

SessionLocal: sessionmaker[Session] = sessionmaker(
    bind=engine,
    class_=Session,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a synchronous SQLAlchemy session and guarantee cleanup on exit."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_PLACEHOLDER_KEY_MARKERS: tuple[str, ...] = (
    "your-",
    "your_",
    "placeholder",
    "change-me",
    "changeme",
    "replace-me",
    "example",
)


def check_production_config_readiness() -> tuple[bool, str | None]:
    """Verify required production agent, origin, and encryption config without exposing values."""
    if settings.app_env.strip().lower() != "production":
        return (True, None)
    if settings.llm_provider == "mock":
        return (False, "config_incomplete")
    origins = list(settings.cors_allowed_origins or [])
    if any(not o.strip() or o.strip() == "*" for o in origins):
        return (False, "config_incomplete")
    approval_key = (settings.agent_approval_key or "").strip()
    if not approval_key:
        return (False, "config_incomplete")
    try:
        from cryptography.fernet import Fernet

        Fernet(approval_key.encode("ascii"))
    except Exception:
        return (False, "config_incomplete")
    if settings.llm_provider == "gemini":
        gem_key = (settings.gemini_api_key or "").strip()
        gem_low = gem_key.lower()
        if (
            not gem_key
            or gem_key.startswith("<")
            or any(marker in gem_low for marker in _PLACEHOLDER_KEY_MARKERS)
        ):
            return (False, "config_incomplete")
    return (True, None)


def check_database_readiness(
    target_engine: Engine | None = None,
    *,
    check_config: bool = False,
) -> tuple[bool, str | None]:
    """Verify DB connectivity, required catalogue/chat tables, migration revision, and counts.

    Uses read-only lightweight queries and returns sanitized reason codes without credentials.
    """
    active_engine = target_engine if target_engine is not None else engine
    try:
        with active_engine.connect() as conn:
            result = conn.execute(text("SELECT 1")).scalar_one()
            if result != 1:
                return (False, "unexpected_result")

            existing_tables = set(inspect(conn).get_table_names())
            base_tables = (
                set(EXPECTED_CATALOGUE_COUNTS)
                | set(REQUIRED_COMMERCE_TABLES)
                | set(REQUIRED_CHAT_TABLES)
            )
            if not base_tables.issubset(existing_tables):
                return (False, "schema_missing")

            if "alembic_version" not in existing_tables:
                return (False, "migration_incompatible")
            revisions = {
                str(r)
                for r in conn.execute(text("SELECT version_num FROM alembic_version")).scalars()
            }
            if len(revisions) != 1 or not revisions.issubset(COMPATIBLE_ALEMBIC_REVISIONS):
                return (False, "migration_incompatible")
            active_revision = next(iter(revisions))
            if active_revision == "0005_group_ordering" and not REQUIRED_GROUP_TABLES.issubset(
                existing_tables
            ):
                return (False, "schema_missing")

            counts_row = (
                conn.execute(
                    text(
                        "SELECT "
                        "(SELECT COUNT(*) FROM restaurants) AS restaurants, "
                        "(SELECT COUNT(*) FROM dishes) AS dishes, "
                        "(SELECT COUNT(*) FROM allergens) AS allergens, "
                        "(SELECT COUNT(*) FROM dish_allergens) AS dish_allergens"
                    )
                )
                .mappings()
                .one()
            )

            for table_name, expected_count in EXPECTED_CATALOGUE_COUNTS.items():
                if counts_row[table_name] != expected_count:
                    return (False, "catalogue_not_ready")

        if check_config:
            cfg_ok, cfg_reason = check_production_config_readiness()
            if not cfg_ok:
                return (False, cfg_reason)

        return (True, None)
    except (SQLAlchemyError, OSError, ValueError) as exc:
        return (False, type(exc).__name__)
