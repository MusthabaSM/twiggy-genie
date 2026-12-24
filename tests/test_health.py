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
    EXPECTED_CATALOGUE_COUNTS,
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
    monkeypatch.setattr(health_module, "check_database_readiness", lambda: (True, None))
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "connected",
        "catalogue": "ready",
    }


def test_ready_endpoint_returns_503_when_db_unavailable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module,
        "check_database_readiness",
        lambda: (False, "OperationalError"),
    )
    response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["database"] == "unavailable"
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

        # Create minimal catalogue tables (empty rows)
        with test_engine.begin() as conn:
            for table in EXPECTED_CATALOGUE_COUNTS:
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))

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


def test_ready_endpoint_returns_503_on_partial_catalogue(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module,
        "check_database_readiness",
        lambda: (False, "catalogue_not_ready"),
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
