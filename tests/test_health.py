"""Tests for /health, /ready, CORS, request IDs, DB cleanup, and error sanitization."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import text

from app.api import health as health_module
from app.core.config import settings
from app.db import session as db_session
from app.db.base import Base
from app.db.session import (
    COMPATIBLE_ALEMBIC_REVISIONS,
    EXPECTED_CATALOGUE_COUNTS,
    REQUIRED_CHAT_TABLES,
    REQUIRED_COMMERCE_TABLES,
    REQUIRED_GROUP_TABLES,
    check_database_readiness,
    create_db_engine,
    get_db,
)
from app.main import create_app


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def test_shared_database_contract_exports() -> None:
    assert hasattr(Base, "metadata")
    assert db_session.engine is not None
    assert db_session.SessionLocal is not None
    assert callable(db_session.get_db)
    assert isinstance(settings.database_url, str)


def test_health_endpoint_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == settings.app_name
    assert body["environment"] == settings.app_env
    assert response.headers.get("X-Request-ID")


def test_request_id_echoed_when_valid_and_replaced_when_invalid(client: TestClient) -> None:
    resp_valid = client.get("/health", headers={"X-Request-ID": "req-abc_123"})
    assert resp_valid.headers["X-Request-ID"] == "req-abc_123"

    resp_invalid = client.get("/health", headers={"X-Request-ID": "bad header with spaces!"})
    returned = resp_invalid.headers["X-Request-ID"]
    assert returned != "bad header with spaces!"
    assert len(returned) == 32


def test_ready_endpoint_returns_200_when_db_connected(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(health_module, "check_database_readiness", lambda **_kwargs: (True, None))
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "connected",
        "catalogue": "ready",
        "schema": "compatible",
        "configuration": "ready",
    }


def test_ready_endpoint_returns_503_when_db_unavailable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module,
        "check_database_readiness",
        lambda **_kwargs: (False, "OperationalError"),
    )
    response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["database"] == "unavailable"
    assert body["configuration"] == "unchecked"
    assert body["catalogue"] == "unavailable"
    assert body["error"]["code"] == "DATABASE_UNAVAILABLE"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]
    assert "postgresql" not in response.text.lower()


def test_ready_endpoint_returns_503_on_empty_unmigrated_database(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_engine = create_db_engine("sqlite:///:memory:")
    try:
        monkeypatch.setattr(db_session, "engine", empty_engine)
        response = client.get("/ready", headers={"X-Request-ID": "req-empty-db"})
        assert response.status_code == 503
        body = response.json()
        assert body["error"]["code"] == "DATABASE_SCHEMA_MISSING"
        assert body["configuration"] == "unchecked"
        assert body["database"] == "connected"
        assert body["catalogue"] == "unavailable"
        assert body["error"]["request_id"] == "req-empty-db"
        assert response.headers["X-Request-ID"] == "req-empty-db"
    finally:
        empty_engine.dispose()


def test_check_database_readiness_detects_empty_partial_and_complete_catalogue() -> None:
    test_engine = create_db_engine("sqlite:///:memory:")
    try:
        # Empty DB (no tables)
        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "schema_missing")

        # Catalogue tables only -> missing required chat tables
        with test_engine.begin() as conn:
            for table in EXPECTED_CATALOGUE_COUNTS:
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))

        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "schema_missing")

        # Add required chat tables without non-catalogue commerce tables -> schema_missing
        with test_engine.begin() as conn:
            for table in REQUIRED_CHAT_TABLES:
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "schema_missing")

        # Add non-catalogue commerce tables but omit alembic_version
        with test_engine.begin() as conn:
            for table in REQUIRED_COMMERCE_TABLES | REQUIRED_GROUP_TABLES:
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "migration_incompatible")

        # Old migration revision (0002) rejected
        with test_engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version VALUES ('0002_checkout_context')"))
        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "migration_incompatible")

        # Current compatible head revision with empty catalogue
        head_rev = "0005_group_ordering"
        with test_engine.begin() as conn:
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(
                text("INSERT INTO alembic_version VALUES (:rev)"),
                {"rev": head_rev},
            )
        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "catalogue_not_ready")

        # Populate partial data
        with test_engine.begin() as conn:
            conn.execute(text("INSERT INTO restaurants (id) VALUES (1)"))
        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (False, "catalogue_not_ready")

        # Populate exact expected row counts
        with test_engine.begin() as conn:
            for table, count in EXPECTED_CATALOGUE_COUNTS.items():
                start = 2 if table == "restaurants" else 1
                rows = [{"id": idx} for idx in range(start, count + 1)]
                conn.execute(text(f"INSERT INTO {table} (id) VALUES (:id)"), rows)

        ready, reason = check_database_readiness(test_engine)
        assert (ready, reason) == (True, None)
    finally:
        test_engine.dispose()


def test_ready_endpoint_rejects_incompatible_migration_and_missing_prod_config(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module,
        "check_database_readiness",
        lambda **_kwargs: (False, "migration_incompatible"),
    )
    resp_mig = client.get("/ready")
    assert resp_mig.status_code == 503
    assert resp_mig.json()["error"]["code"] == "DATABASE_MIGRATION_INCOMPATIBLE"
    assert resp_mig.json()["schema"] == "unavailable"
    assert resp_mig.json()["configuration"] == "unchecked"

    monkeypatch.setattr(
        health_module,
        "check_database_readiness",
        lambda **_kwargs: (False, "config_incomplete"),
    )
    resp_cfg = client.get("/ready")
    assert resp_cfg.status_code == 503
    assert resp_cfg.json()["error"]["code"] == "CONFIGURATION_INVALID"
    assert resp_cfg.json()["configuration"] == "invalid"
    assert resp_cfg.json()["catalogue"] == "ready"
    assert "GEMINI_API_KEY" not in resp_cfg.text
    assert "AGENT_APPROVAL_KEY" not in resp_cfg.text


def test_production_config_readiness_checks_fernet_and_gemini_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.fernet import Fernet

    from app.db.session import check_production_config_readiness

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "agent_approval_key", "")
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    assert check_production_config_readiness() == (False, "config_incomplete")

    valid_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "agent_approval_key", valid_key)
    assert check_production_config_readiness() == (False, "config_incomplete")

    monkeypatch.setattr(settings, "gemini_api_key", "dummy-nonempty-key")
    monkeypatch.setattr(settings, "cors_allowed_origins", ["https://twiggy-genie-ui.vercel.app"])
    assert check_production_config_readiness() == (True, None)

    monkeypatch.setattr(settings, "llm_provider", "mock")
    assert check_production_config_readiness() == (False, "config_incomplete")
    monkeypatch.setattr(settings, "llm_provider", "gemini")

    monkeypatch.setattr(settings, "gemini_api_key", "your-gemini-api-key")
    assert check_production_config_readiness() == (False, "config_incomplete")
    monkeypatch.setattr(settings, "gemini_api_key", "dummy-nonempty-key")

    monkeypatch.setattr(settings, "cors_allowed_origins", ["*"])
    assert check_production_config_readiness() == (False, "config_incomplete")
    monkeypatch.setattr(settings, "cors_allowed_origins", ["https://twiggy-genie-ui.vercel.app"])

    monkeypatch.setattr(settings, "agent_approval_key", "not-a-valid-fernet-key")
    assert check_production_config_readiness() == (False, "config_incomplete")


def test_check_database_readiness_accepts_0004_and_0005_compatibly() -> None:
    assert {"0004_chat_request_idempotency", "0005_group_ordering"} == COMPATIBLE_ALEMBIC_REVISIONS
    test_engine = create_db_engine("sqlite:///:memory:")
    try:
        with test_engine.begin() as conn:
            for table in (
                set(EXPECTED_CATALOGUE_COUNTS)
                | set(REQUIRED_COMMERCE_TABLES)
                | set(REQUIRED_CHAT_TABLES)
            ):
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0004_chat_request_idempotency')")
            )
            for table, count in EXPECTED_CATALOGUE_COUNTS.items():
                rows = [{"id": idx} for idx in range(1, count + 1)]
                conn.execute(text(f"INSERT INTO {table} (id) VALUES (:id)"), rows)

        # Valid 0004 schema without group tables is accepted for zero-downtime rollout.
        assert check_database_readiness(test_engine) == (True, None)

        # 0005 revision without group tables must fail as schema_missing.
        with test_engine.begin() as conn:
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(text("INSERT INTO alembic_version VALUES ('0005_group_ordering')"))
        assert check_database_readiness(test_engine) == (False, "schema_missing")

        # Mixed dual revisions must fail as migration_incompatible.
        with test_engine.begin() as conn:
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0004_chat_request_idempotency')")
            )
        assert check_database_readiness(test_engine) == (False, "migration_incompatible")

        # Adding all group tables with single 0005 revision succeeds.
        with test_engine.begin() as conn:
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(text("INSERT INTO alembic_version VALUES ('0005_group_ordering')"))
            for table in REQUIRED_GROUP_TABLES:
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        assert check_database_readiness(test_engine) == (True, None)

        # Unsupported revision 0003 stays rejected.
        with test_engine.begin() as conn:
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(text("INSERT INTO alembic_version VALUES ('0003_agent_conversations')"))
        assert check_database_readiness(test_engine) == (False, "migration_incompatible")
    finally:
        test_engine.dispose()


def test_group_endpoints_fail_closed_on_0004_schema(client: TestClient, monkeypatch) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.core.auth import AuthenticatedUser, get_current_user

    eng_0004 = create_db_engine("sqlite:///:memory:")
    try:
        with eng_0004.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0004_chat_request_idempotency')")
            )
        factory = sessionmaker(bind=eng_0004, autoflush=False, expire_on_commit=False)

        def _override_db():
            with factory() as s:
                yield s

        from uuid import uuid4

        app = create_app()
        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            user_id=uuid4(), email="u@example.com", is_eval=True, token_id=uuid4()
        )
        local = TestClient(app, raise_server_exceptions=False)
        for method, path in (("GET", "/api/groups"), ("POST", "/api/groups")):
            resp = local.request(method, path)
            assert resp.status_code == 503
            assert resp.json()["error"]["code"] == "GROUP_ORDERING_UNAVAILABLE"
    finally:
        eng_0004.dispose()


def test_ready_endpoint_wires_check_config_true_in_production(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    test_engine = create_db_engine(f"sqlite:///{(tmp_path / 'ready.db').as_posix()}")
    try:
        head_rev = next(iter(COMPATIBLE_ALEMBIC_REVISIONS))
        with test_engine.begin() as conn:
            for table in (
                set(EXPECTED_CATALOGUE_COUNTS)
                | set(REQUIRED_COMMERCE_TABLES)
                | set(REQUIRED_CHAT_TABLES)
                | set(REQUIRED_GROUP_TABLES)
            ):
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version VALUES (:rev)"), {"rev": head_rev})
            for table, count in EXPECTED_CATALOGUE_COUNTS.items():
                rows = [{"id": idx} for idx in range(1, count + 1)]
                conn.execute(text(f"INSERT INTO {table} (id) VALUES (:id)"), rows)

        monkeypatch.setattr(db_session, "engine", test_engine)
        monkeypatch.setattr(settings, "app_env", "production")
        monkeypatch.setattr(settings, "agent_approval_key", "")
        resp = client.get("/ready")
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "CONFIGURATION_INVALID"
        assert resp.json()["configuration"] == "invalid"
        assert "AGENT_APPROVAL_KEY" not in resp.text
    finally:
        test_engine.dispose()


def test_ready_endpoint_returns_503_on_partial_catalogue(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module,
        "check_database_readiness",
        lambda **_kwargs: (False, "catalogue_not_ready"),
    )
    response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "CATALOGUE_NOT_READY"
    assert body["database"] == "connected"
    assert body["catalogue"] == "unavailable"


def test_get_db_closes_session_even_on_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_session = MagicMock()
    monkeypatch.setattr(db_session, "SessionLocal", lambda: mock_session)
    gen = get_db()
    yielded = next(gen)
    assert yielded is mock_session
    with pytest.raises(RuntimeError, match="boom"):
        gen.throw(RuntimeError("boom"))
    mock_session.close.assert_called_once()


def test_not_found_uses_consistent_error_envelope(client: TestClient) -> None:
    response = client.get("/non-existent-route")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "HTTP_404"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_http_exception_preserves_framework_headers(client: TestClient) -> None:
    response = client.post("/health")
    assert response.status_code == 405
    assert "allow" in {k.lower() for k in response.headers}
    assert "GET" in response.headers["Allow"]
    assert response.json()["error"]["code"] == "HTTP_405"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


def test_unhandled_exception_is_sanitized_and_preserves_request_id() -> None:
    app = create_app()

    @app.get("/_boom")
    def boom() -> None:
        raise RuntimeError("postgresql://user:MY_REAL_SECRET@host/db crashed")

    local_client = TestClient(app, raise_server_exceptions=False)

    response = local_client.get("/_boom", headers={"X-Request-ID": "req-500-check"})
    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert response.headers["X-Request-ID"] == "req-500-check"
    assert body["error"]["request_id"] == "req-500-check"
    assert "MY_REAL_SECRET" not in response.text
    assert "Traceback" not in response.text

    auto_response = local_client.get("/_boom")
    assert auto_response.status_code == 500
    auto_id = auto_response.headers.get("X-Request-ID")
    assert auto_id
    assert auto_response.json()["error"]["request_id"] == auto_id
    assert "MY_REAL_SECRET" not in auto_response.text


def test_validation_error_does_not_echo_sensitive_input() -> None:
    app = create_app()

    class SamplePayload(BaseModel):
        count: int

    @app.post("/_validate")
    def validate(payload: SamplePayload) -> dict[str, int]:
        return {"count": payload.count}

    local_client = TestClient(app, raise_server_exceptions=False)
    response = local_client.post("/_validate", json={"count": "SUPER_SECRET_INPUT"})
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "SUPER_SECRET_INPUT" not in response.text


def test_cors_allows_configured_origin_and_blocks_unknown(client: TestClient) -> None:
    allowed_origin = settings.cors_allowed_origins[0] if settings.cors_allowed_origins else ""
    if allowed_origin:
        ok_resp = client.options(
            "/health",
            headers={
                "Origin": allowed_origin,
                "Access-Control-Request-Method": "GET",
            },
        )
        assert ok_resp.headers.get("access-control-allow-origin") == allowed_origin

    bad_resp = client.options(
        "/health",
        headers={
            "Origin": "https://evil.invalid",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert bad_resp.headers.get("access-control-allow-origin") != "https://evil.invalid"


def test_startup_log_never_includes_database_url(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    import app.main as main_module

    # Preserve pytest's caplog handler (configure_logging replaces root handlers).
    monkeypatch.setattr(main_module, "configure_logging", lambda _level: None)
    app = create_app()
    with caplog.at_level(logging.INFO, logger="app.main"), TestClient(app):
        pass

    text_logs = caplog.text.lower()
    assert "database_configured=" in text_logs
    assert "postgresql" not in text_logs
    assert "sqlite" not in text_logs
    start_line = next(line for line in caplog.text.splitlines() if "Starting " in line)
    assert "://" not in start_line
