"""FastAPI application entrypoint and clean MCP integration hook for Twiggy Genie."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Any, Protocol

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Match, NoMatchFound
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.auth import router as auth_router
from app.api.bonus_discovery import router as bonus_discovery_router
from app.api.chat import router as chat_router
from app.api.commerce import router as commerce_router
from app.api.group_order import router as group_order_router
from app.api.health import router as health_router
from app.api.orders import router as orders_router
from app.api.profile import router as profile_router
from app.api.restaurants import router as restaurants_router
from app.core.config import settings
from app.core.exceptions import build_error_payload, register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx, validate_request_id
from app.db.session import engine

logger = logging.getLogger(__name__)


class McpIntegration(Protocol):
    """Integration contract implemented by Codex's MCP module (app.mcp_server.server)."""

    app: ASGIApp

    def lifespan(self) -> AbstractAsyncContextManager[Any]: ...


class _ExactPathASGIRoute(BaseRoute):
    """Mount an ASGI sub-app at an exact path (e.g., /mcp) without trailing-slash redirects."""

    def __init__(self, path: str, asgi_app: ASGIApp) -> None:
        self.path = path
        self.asgi_app = asgi_app

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and scope.get("path") == self.path:
            return Match.FULL, {}
        return Match.NONE, {}

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.asgi_app(scope, receive, send)

    def url_path_for(self, name: str, /, **path_params: Any) -> str:
        raise NoMatchFound(name, path_params)


def _load_default_mcp_integration() -> McpIntegration | None:
    """Load Codex's MCP factory when app.mcp_server.server exists; propagate real errors."""
    try:
        from app.mcp_server.server import create_mcp_integration
    except ModuleNotFoundError as exc:
        if exc.name in {"app.mcp_server", "app.mcp_server.server"}:
            return None
        raise
    return create_mcp_integration()


def _resolve_request_id(raw_value: str | None) -> str:
    return validate_request_id(raw_value) or uuid.uuid4().hex


def _make_mcp_trailing_slash_rejector(mcp_path: str) -> ASGIApp:
    """Return an explicit JSON 404 for /mcp/ so Starlette never emits a 307 redirect."""

    async def _reject(scope: Scope, _receive: Receive, send: Send) -> None:
        state = scope.get("state") or {}
        req_id = state.get("request_id") or request_id_ctx.get()
        response = JSONResponse(
            status_code=404,
            content=build_error_payload(
                code="HTTP_404",
                message=f"Not found. Use exact endpoint {mcp_path} without a trailing slash.",
                request_id=req_id,
            ),
            headers={"X-Request-ID": req_id} if req_id else None,
        )
        await response(scope, _receive, send)

    return _reject


def create_app(mcp_integration: McpIntegration | None = None) -> FastAPI:
    """Create and configure the FastAPI application with optional MCP integration."""
    active_mcp = mcp_integration if mcp_integration is not None else _load_default_mcp_integration()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Configure sanitized logging, enter MCP lifespan if mounted, and dispose DB pool."""
        configure_logging(settings.log_level)
        logger.info(
            "Starting %s (env=%s, database_configured=%s, mcp_mounted=%s)",
            settings.app_name,
            settings.app_env,
            bool(settings.database_url),
            active_mcp is not None,
        )
        async with AsyncExitStack() as stack:
            stack.callback(engine.dispose)
            if active_mcp is not None:
                await stack.enter_async_context(active_mcp.lifespan())
            yield
        logger.info("Shutdown complete; database engine disposed.")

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
    application.include_router(auth_router)
    application.include_router(profile_router)
    application.include_router(restaurants_router)
    application.include_router(bonus_discovery_router)
    application.include_router(group_order_router)
    application.include_router(commerce_router)
    application.include_router(orders_router)
    application.include_router(chat_router)

    if active_mcp is not None:
        exact_mcp_path = settings.mcp_path.rstrip("/") or "/mcp"
        application.router.routes.append(_ExactPathASGIRoute(exact_mcp_path, active_mcp.app))
        application.router.routes.append(
            _ExactPathASGIRoute(
                f"{exact_mcp_path}/",
                _make_mcp_trailing_slash_rejector(exact_mcp_path),
            )
        )

    return application


app = create_app()
