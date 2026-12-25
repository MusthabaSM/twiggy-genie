"""Typed application settings loaded from the repository root .env file."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from pydantic import AliasChoices, Field, field_validator, model_validator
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

    # Order lifecycle simulation thresholds (seconds elapsed since placement).
    order_stage_seconds_accepted: int = Field(default=30, ge=1)
    order_stage_seconds_preparing: int = Field(default=90, ge=2)
    order_stage_seconds_out_for_delivery: int = Field(default=180, ge=3)
    order_stage_seconds_delivered: int = Field(default=300, ge=4)

    # Order confirmation TTL and high-value extra-approval boundary.
    confirmation_ttl_minutes: int = Field(default=10, ge=1, le=60)
    extra_approval_threshold_inr: Decimal = Field(default=Decimal("2000.00"), ge=0)

    # Phase 5A/5B agent, LLM provider, encrypted approval vault & shared quota settings.
    llm_provider: str = Field(
        default="gemini",
        validation_alias=AliasChoices("LLM_PROVIDER", "llm_provider"),
    )
    llm_model: str = Field(
        default="gemini-3.5-flash-lite",
        validation_alias=AliasChoices("LLM_MODEL", "GEMINI_MODEL", "llm_model"),
    )
    gemini_api_key: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("GEMINI_API_KEY", "gemini_api_key"),
    )
    agent_approval_key: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("AGENT_APPROVAL_KEY", "agent_approval_key"),
    )
    llm_timeout_seconds: float = Field(default=30.0, gt=0, le=120, allow_inf_nan=False)
    agent_turn_deadline_seconds: float = Field(default=120.0, gt=5, le=240, allow_inf_nan=False)
    agent_cleanup_reserve_seconds: float = Field(default=15.0, ge=1, le=60, allow_inf_nan=False)
    agent_max_tool_iterations: int = Field(default=8, ge=1, le=20)
    agent_max_output_tokens: int = Field(default=1024, ge=64, le=8192)
    agent_max_tool_result_chars: int = Field(default=16000, ge=1000, le=100000)
    agent_session_ttl_hours: int = Field(default=24, ge=1, le=720)
    agent_max_history_messages: int = Field(default=20, ge=4, le=100)
    agent_rpm_limit: int = Field(default=12, ge=1, le=1000)
    agent_rpd_limit: int = Field(default=450, ge=1, le=100000)
    agent_user_rpm_limit: int = Field(default=6, ge=1, le=1000)
    mcp_timeout_seconds: float = Field(default=20.0, gt=0, le=120, allow_inf_nan=False)
    mcp_internal_base_url: str | None = Field(default=None)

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

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _validate_llm_provider(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("LLM_PROVIDER must be a string.")
        normalized = value.strip().lower()
        if not normalized:
            return "gemini"
        if normalized not in {"gemini", "mock"}:
            raise ValueError(f"Unsupported LLM_PROVIDER '{normalized}'. Supported: gemini, mock.")
        return normalized

    @field_validator("llm_model", mode="before")
    @classmethod
    def _validate_llm_model(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            return "gemini-3.5-flash-lite"
        return value.strip()

    @field_validator("mcp_internal_base_url", mode="before")
    @classmethod
    def _validate_mcp_internal_base_url(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("MCP_INTERNAL_BASE_URL must be a string.")
        stripped = value.strip()
        if not stripped:
            return None
        from urllib.parse import urlsplit

        parsed = urlsplit(stripped)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("MCP_INTERNAL_BASE_URL must be an absolute http/https URL.")
        if parsed.username is not None or parsed.password is not None or "*" in parsed.netloc:
            raise ValueError(
                "MCP_INTERNAL_BASE_URL must not contain credentials or wildcard hosts."
            )
        return stripped.rstrip("/")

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

    @model_validator(mode="after")
    def _validate_order_stage_thresholds(self) -> Settings:
        if not (
            self.order_stage_seconds_accepted
            < self.order_stage_seconds_preparing
            < self.order_stage_seconds_out_for_delivery
            < self.order_stage_seconds_delivered
        ):
            raise ValueError(
                "Order stage thresholds must be strictly increasing "
                "(accepted < preparing < out_for_delivery < delivered)."
            )
        if self.extra_approval_threshold_inr != Decimal("2000.00"):
            raise ValueError(
                "EXTRA_APPROVAL_THRESHOLD_INR must remain 2000.00 to match the DB check constraint."
            )
        if self.agent_cleanup_reserve_seconds >= self.agent_turn_deadline_seconds:
            raise ValueError(
                "AGENT_CLEANUP_RESERVE_SECONDS must be strictly less than "
                "AGENT_TURN_DEADLINE_SECONDS."
            )
        return self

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
