"""FastAPI application entrypoint for Twiggy Genie backend foundation."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx, validate_request_id
from app.db.session import engine

logger = logging.getLogger(__name__)


def _resolve_request_id(raw_value: str | None) -> str:
    return validate_request_id(raw_value) or uuid.uuid4().hex


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Configure sanitized logging on startup and dispose DB pool on shutdown."""
    configure_logging(settings.log_level)
    logger.info(
        "Starting %s (env=%s, database=%s)",
        settings.app_name,
        settings.app_env,
        settings.safe_database_url,
    )
    try:
        yield
    finally:
        engine.dispose()
        logger.info("Shutdown complete; database engine disposed.")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )

    allow_credentials = "*" not in settings.cors_allowed_origins
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )

    @application.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = _resolve_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
        token = request_id_ctx.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        # Restore correlation ID briefly for the completion log record.
        log_token = request_id_ctx.set(request_id)
        try:
            logger.info(
                "HTTP request completed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
        finally:
            request_id_ctx.reset(log_token)
        return response

    register_exception_handlers(application)
    application.include_router(health_router)
    return application


app = create_app()
