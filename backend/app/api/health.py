"""Health and database readiness probe endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.exceptions import build_error_payload, resolve_request_id
from app.db.session import check_database_readiness

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

_READINESS_ERRORS: dict[str, tuple[str, str]] = {
    "schema_missing": (
        "DATABASE_SCHEMA_MISSING",
        "Required database schema is unavailable.",
    ),
    "migration_incompatible": (
        "DATABASE_MIGRATION_INCOMPATIBLE",
        "Database migration revision is incompatible with this release.",
    ),
    "catalogue_not_ready": (
        "CATALOGUE_NOT_READY",
        "Required catalogue data is missing or incomplete.",
    ),
    "config_incomplete": (
        "CONFIGURATION_INVALID",
        "Required production configuration is incomplete.",
    ),
}


@router.get("/health", summary="Liveness check")
def health_check() -> dict[str, str]:
    """Verify the FastAPI application process is running."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.app_env,
    }


@router.get("/ready", summary="Readiness check")
def readiness_check(request: Request) -> JSONResponse:
    """Verify DB connectivity, schema/migration parity, catalogue counts, and prod config."""
    ready, reason = check_database_readiness(check_config=True)
    req_id = resolve_request_id(request)
    if ready:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "ready",
                "database": "connected",
                "catalogue": "ready",
                "schema": "compatible",
                "configuration": "ready",
            },
            headers={"X-Request-ID": req_id},
        )

    code, message = _READINESS_ERRORS.get(
        reason or "",
        ("DATABASE_UNAVAILABLE", "Database connectivity check failed."),
    )
    logger.warning(
        "Readiness check failed (%s)",
        reason or "unknown",
        extra={"error_code": code},
    )
    payload = build_error_payload(code=code, message=message, request_id=req_id)
    payload["status"] = "unavailable"
    payload["database"] = "unavailable" if code == "DATABASE_UNAVAILABLE" else "connected"
    payload["catalogue"] = "ready" if code == "CONFIGURATION_INVALID" else "unavailable"
    payload["schema"] = (
        "compatible" if code in {"CATALOGUE_NOT_READY", "CONFIGURATION_INVALID"} else "unavailable"
    )
    payload["configuration"] = "invalid" if code == "CONFIGURATION_INVALID" else "unchecked"
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload,
        headers={"X-Request-ID": req_id},
    )
