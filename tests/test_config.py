"""Tests for backend configuration normalization, env loading, and redaction."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.core.config import (
    ROOT_DIR,
    ROOT_ENV_FILE,
    Settings,
    normalize_database_url,
    sanitize_database_url,
)
from app.core.locations import (
    CITY_FALLBACK_COORDINATES,
    get_city_fallback_coordinates,
    resolve_coordinates,
)
from app.core.logging import SecretRedactingFilter, sanitize_text


def test_root_env_path_is_independent_of_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expected_root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)
    assert ROOT_DIR.resolve() == expected_root
    assert ROOT_ENV_FILE.resolve() == (expected_root / ".env").resolve()


def test_normalize_postgres_url_upgrades_to_psycopg3_and_preserves_ssl() -> None:
    raw = (
        "postgres://demo_user:demo_pass@ep-cool.us-east-2.aws.neon.tech/twiggy"
        "?sslmode=require&channel_binding=require"
    )
    normalized = normalize_database_url(raw)
    assert normalized.startswith("postgresql+psycopg://demo_user:demo_pass@")
    assert "sslmode=require" in normalized
    assert "channel_binding=require" in normalized


def test_normalize_neon_url_adds_sslmode_when_missing() -> None:
    raw = "postgresql://demo_user:demo_pass@ep-cool.us-east-2.aws.neon.tech/twiggy"
    normalized = normalize_database_url(raw)
    assert normalized.startswith("postgresql+psycopg://")
    assert "sslmode=require" in normalized


def test_normalize_preserves_explicit_non_neon_url() -> None:
    raw = "postgresql+psycopg://local_u:local_p@localhost:5432/twiggy_db"
    normalized = normalize_database_url(raw)
    assert normalized == raw


def test_normalize_rejects_empty_and_invalid_without_leaking_secret() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        normalize_database_url("   ")

    with pytest.raises(ValueError) as exc_info:
        normalize_database_url("not-a-url-SECRET_TOKEN_XYZ")
    assert "SECRET_TOKEN_XYZ" not in str(exc_info.value)

    with pytest.raises(ValueError, match="Unsupported database driver"):
        normalize_database_url("mysql://u:p@host/db")


def test_sanitize_database_url_and_settings_repr_hide_password() -> None:
    raw = "postgresql://demo_user:TOPSECRET99@ep-demo.neon.tech/neondb?sslmode=require"
    safe = sanitize_database_url(raw)
    assert "TOPSECRET99" not in safe
    assert "ep-demo.neon.tech" in safe
    assert "sslmode=require" in safe

    query_secret = (
        "postgresql://demo_user@ep-demo.neon.tech/neondb?password=QUERYSECRET77&sslmode=require"
    )
    safe_query = sanitize_database_url(query_secret)
    assert "QUERYSECRET77" not in safe_query
    assert "sslmode=require" in safe_query

    cfg = Settings(_env_file=None, DATABASE_URL=raw)
    assert "TOPSECRET99" not in repr(cfg)
    assert "TOPSECRET99" not in cfg.safe_database_url
    assert cfg.database_url.startswith("postgresql+psycopg://")


def test_cors_origins_parsing_supports_csv_and_json_and_empty() -> None:
    csv_cfg = Settings(
        _env_file=None,
        CORS_ALLOWED_ORIGINS="http://localhost:5173, https://example.com ",
    )
    assert csv_cfg.cors_allowed_origins == ["http://localhost:5173", "https://example.com"]

    json_cfg = Settings(
        _env_file=None,
        CORS_ALLOWED_ORIGINS='["https://a.example","https://b.example"]',
    )
    assert json_cfg.cors_allowed_origins == ["https://a.example", "https://b.example"]

    empty_cfg = Settings(_env_file=None, CORS_ALLOWED_ORIGINS="")
    assert empty_cfg.cors_allowed_origins == []


def test_log_sanitization_redacts_credentials_and_tokens() -> None:
    sample = (
        "connect failed for postgresql+psycopg://alice:SuperSecretPass@host/db "
        "Bearer abc.def.ghi api_key=my_fake_key "
        'password="multi word passphrase" '
        '{"password": "json_secret_value", "token": "tok_999"}'
    )
    cleaned = sanitize_text(sample)
    assert "SuperSecretPass" not in cleaned
    assert "abc.def.ghi" not in cleaned
    assert "my_fake_key" not in cleaned
    assert "multi word passphrase" not in cleaned
    assert "passphrase" not in cleaned
    assert "json_secret_value" not in cleaned
    assert "tok_999" not in cleaned
    assert "***" in cleaned
    assert "[REDACTED]" in cleaned

    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="DSN=%s",
        args=("postgresql://bob:HiddenPW@db.example/app",),
        exc_info=None,
    )
    assert SecretRedactingFilter().filter(record) is True
    assert "HiddenPW" not in record.getMessage()


def test_pool_settings_validation() -> None:
    cfg = Settings(
        _env_file=None,
        DB_POOL_SIZE=3,
        DB_MAX_OVERFLOW=2,
        DB_POOL_RECYCLE=180,
        DB_CONNECT_TIMEOUT=8,
    )
    assert cfg.db_pool_size == 3
    assert cfg.db_max_overflow == 2
    assert cfg.db_pool_recycle == 180
    assert cfg.db_connect_timeout == 8
    assert cfg.db_pool_pre_ping is True


def test_city_fallback_coordinates_cover_all_six_cities_and_are_immutable() -> None:
    expected_cities = {"Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"}
    assert set(CITY_FALLBACK_COORDINATES) == expected_cities
    for city, coord in CITY_FALLBACK_COORDINATES.items():
        assert -90.0 <= coord.lat <= 90.0
        assert -180.0 <= coord.lng <= 180.0
        assert get_city_fallback_coordinates(city.lower()) == coord

    with pytest.raises(TypeError):
        CITY_FALLBACK_COORDINATES["Bengaluru"] = CITY_FALLBACK_COORDINATES["Pune"]  # type: ignore[index]

    with pytest.raises(ValueError, match="Unsupported city"):
        get_city_fallback_coordinates("Atlantis")


def test_resolve_coordinates_explicit_fallback_and_validation() -> None:
    fallback, used = resolve_coordinates("Mumbai")
    assert used is True
    assert fallback == CITY_FALLBACK_COORDINATES["Mumbai"]

    explicit, used = resolve_coordinates("Mumbai", lat=19.0760, lng=72.8777)
    assert used is False
    assert (explicit.lat, explicit.lng) == (19.0760, 72.8777)

    with pytest.raises(ValueError, match="both be provided"):
        resolve_coordinates("Mumbai", lat=19.0760)

    with pytest.raises(ValueError, match="outside valid"):
        resolve_coordinates("Mumbai", lat=95.0, lng=72.8777)


def test_serverless_pool_configuration_values() -> None:
    cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://demo_user:demo_pass@ep-demo.neon.tech/neondb?sslmode=require",
        DB_POOL_SIZE=1,
        DB_MAX_OVERFLOW=2,
        DB_POOL_RECYCLE=180,
        DB_POOL_PRE_PING=True,
        DB_CONNECT_TIMEOUT=10,
    )
    assert cfg.db_pool_size == 1
    assert cfg.db_max_overflow == 2
    assert cfg.db_pool_recycle == 180
    assert cfg.db_pool_pre_ping is True
    assert cfg.db_connect_timeout == 10

    from app.db.session import create_db_engine

    pg_engine = create_db_engine(
        cfg.database_url,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_recycle=cfg.db_pool_recycle,
        pool_pre_ping=cfg.db_pool_pre_ping,
        connect_timeout=cfg.db_connect_timeout,
    )
    try:
        assert pg_engine.dialect.name == "postgresql"
        assert pg_engine.dialect.driver == "psycopg"
        assert pg_engine.pool.size() == 1
        assert pg_engine.pool._max_overflow == 2
        assert pg_engine.pool._recycle == 180
        assert pg_engine.pool._pre_ping is True
    finally:
        pg_engine.dispose()


def test_mcp_transport_security_supports_vercel_hosts_and_rejects_wildcards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.mcp_server.server import transport_security

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.example.com")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "Twiggy-Genie.vercel.app")
    monkeypatch.setenv("VERCEL_BRANCH_URL", "twiggy-genie-git-auth-mcp.vercel.app")
    monkeypatch.setenv("VERCEL_URL", "twiggy-genie-abc123.vercel.app")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "custom-mcp.example.org, second.example.org")

    sec = transport_security()
    assert sec.enable_dns_rebinding_protection is True
    assert "localhost" in sec.allowed_hosts
    assert "127.0.0.1:*" in sec.allowed_hosts
    assert "api.example.com" in sec.allowed_hosts
    assert "twiggy-genie.vercel.app" in sec.allowed_hosts
    assert "twiggy-genie-git-auth-mcp.vercel.app" in sec.allowed_hosts
    assert "twiggy-genie-abc123.vercel.app" in sec.allowed_hosts
    assert "custom-mcp.example.org" in sec.allowed_hosts
    assert "second.example.org" in sec.allowed_hosts
    assert "https://twiggy-genie.vercel.app" in sec.allowed_origins
    assert all("*" not in origin for origin in sec.allowed_origins)

    for bad_env, bad_val in (
        ("VERCEL_URL", "*.vercel.app"),
        ("VERCEL_URL", "https://twiggy.vercel.app"),
        ("VERCEL_URL", "twiggy.vercel.app/path"),
        ("MCP_ALLOWED_HOSTS", "user@twiggy.example"),
        ("MCP_ALLOWED_HOSTS", "bad host.example"),
    ):
        monkeypatch.setenv(bad_env, bad_val)
        with pytest.raises(ValueError):
            transport_security()
        monkeypatch.delenv(bad_env, raising=False)

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://user:pass@twiggy.example")
    with pytest.raises(ValueError, match="without credentials"):
        transport_security()


def test_eval_default_budget_accepts_empty_string_and_decimal() -> None:
    from decimal import Decimal

    empty_cfg = Settings(_env_file=None, EVAL_DEFAULT_BUDGET="")
    assert empty_cfg.eval_default_budget is None

    whitespace_cfg = Settings(_env_file=None, EVAL_DEFAULT_BUDGET="   ")
    assert whitespace_cfg.eval_default_budget is None

    set_cfg = Settings(_env_file=None, EVAL_DEFAULT_BUDGET="500.00")
    assert set_cfg.eval_default_budget == Decimal("500.00")

    speed_cfg = Settings(_env_file=None)
    assert speed_cfg.delivery_speed_kmh == 25.0
    assert speed_cfg.delivery_road_factor == 1.3
