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


def check_database_readiness(target_engine: Engine | None = None) -> tuple[bool, str | None]:
    """Verify DB connectivity, required schema tables, and expected catalogue seed counts.

    Uses read-only lightweight queries and returns sanitized reason codes without credentials.
    """
    active_engine = target_engine if target_engine is not None else engine
    try:
        with active_engine.connect() as conn:
            result = conn.execute(text("SELECT 1")).scalar_one()
            if result != 1:
                return (False, "unexpected_result")

            existing_tables = set(inspect(conn).get_table_names())
            if not set(EXPECTED_CATALOGUE_COUNTS).issubset(existing_tables):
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

        return (True, None)
    except (SQLAlchemyError, OSError, ValueError) as exc:
        return (False, type(exc).__name__)
