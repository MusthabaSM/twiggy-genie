"""Typed application settings loaded from the repository root .env file."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# backend/app/core/config.py -> parents[3] is the repository root.
ROOT_DIR = Path(__file__).resolve().parents[3]
ROOT_ENV_FILE = ROOT_DIR / ".env"

_POSTGRES_DRIVER_MAP = {
    "postgres": "postgresql+psycopg",
    "postgresql": "postgresql+psycopg",
    "postgresql+psycopg": "postgresql+psycopg",
}
_SUPPORTED_SCHEMES = set(_POSTGRES_DRIVER_MAP) | {"sqlite", "sqlite+pysqlite"}


def normalize_database_url(raw_url: str) -> str:
    """Normalize PostgreSQL URLs to use psycopg 3 while preserving SSL and query parameters.

    Never echoes the raw URL or password in raised error messages.
    """
    value = raw_url.strip()
    if not value:
        raise ValueError("DATABASE_URL must not be empty.")

    try:
        parsed = make_url(value)
    except (ArgumentError, ValueError) as exc:
        raise ValueError("DATABASE_URL is not a valid SQLAlchemy database URL.") from exc

    drivername = parsed.drivername.lower()
    if drivername not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"Unsupported database driver '{drivername}'. "
            "Expected PostgreSQL (psycopg 3) or SQLite."
        )

    if drivername in _POSTGRES_DRIVER_MAP:
        target_driver = _POSTGRES_DRIVER_MAP[drivername]
        query = dict(parsed.query)
        host = (parsed.host or "").lower()
        if host.endswith(".neon.tech") and "sslmode" not in query:
            query["sslmode"] = "require"
        parsed = parsed.set(drivername=target_driver, query=query)

    return parsed.render_as_string(hide_password=False)


_SENSITIVE_QUERY_KEYS = {
    "password",
    "pass",
    "pwd",
    "secret",
    "token",
    "api_key",
    "sslpassword",
    "sslkey",
}


def sanitize_database_url(raw_url: str) -> str:
    """Return a credential-free display form of a database URL safe for logs."""
    value = (raw_url or "").strip()
    if not value:
        return "<unconfigured>"
    try:
        parsed = make_url(value)
        if parsed.query:
            redacted_query = {
                key: "***" if key.lower() in _SENSITIVE_QUERY_KEYS else val
                for key, val in parsed.query.items()
            }
            parsed = parsed.set(query=redacted_query)
        return parsed.render_as_string(hide_password=True)
    except (ArgumentError, ValueError):
        return "<invalid-database-url>"


class Settings(BaseSettings):
    """Typed backend configuration sourced from environment variables and root .env."""

    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Twiggy Genie API"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = "INFO"

    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://localhost:8000"]
    )

    database_url: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("DATABASE_URL", "database_url"),
    )

    # Conservative defaults suited for a small managed PostgreSQL deployment (e.g., Neon).
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout: int = Field(default=30, ge=1, le=120)
    db_pool_recycle: int = Field(default=300, ge=30, le=3600)
    db_pool_pre_ping: bool = True
    db_connect_timeout: int = Field(default=10, ge=1, le=60)
    db_echo: bool = False

    # Commerce ETA defaults (all-inclusive pricing: zero fees/tax, no dispatch buffer).
    delivery_speed_kmh: float = Field(default=25.0, gt=0, allow_inf_nan=False)
    delivery_road_factor: float = Field(default=1.3, ge=1.0, allow_inf_nan=False)

    dataset_dir: str = "data/twiggy_genie_v1"

    # Auth, eval token, rate limiting, and MCP path settings.
    auth_token_ttl_hours: int = Field(default=72, ge=1, le=720)
    eval_token_ttl_hours: int = Field(default=24, ge=1, le=720)
    eval_default_budget: Decimal | None = Field(default=None, ge=0)
    auth_rate_limit_per_minute: int = Field(default=60, ge=0, le=10000)
    eval_token_rate_limit_per_minute: int = Field(default=120, ge=0, le=10000)
    mcp_path: str = "/mcp"

    @field_validator("log_level", mode="before")
    @classmethod
    def _validate_log_level(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("LOG_LEVEL must be a string.")
        level = value.strip().upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Unsupported LOG_LEVEL '{level}'.")
        return level

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                import json

                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ALLOWED_ORIGINS JSON value must be a list.")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        raise ValueError("CORS_ALLOWED_ORIGINS must be a comma-separated string or list.")

    @field_validator("eval_default_budget", mode="before")
    @classmethod
    def _parse_optional_budget(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _validate_database_url(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("DATABASE_URL must be a string.")
        if not value.strip():
            return ""
        return normalize_database_url(value)

    @property
    def safe_database_url(self) -> str:
        """Credential-free database URL safe for logging and diagnostics."""
        return sanitize_database_url(self.database_url)

    @property
    def resolved_dataset_dir(self) -> Path:
        """Resolve dataset directory relative to the repository root when relative."""
        path = Path(self.dataset_dir)
        return path if path.is_absolute() else (ROOT_DIR / path).resolve()


settings = Settings()
