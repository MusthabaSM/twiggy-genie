"""Consistent, sanitized JSON exception handling for FastAPI."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import request_id_ctx, sanitize_text, validate_request_id

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Application-level exception mapped deterministically to a JSON error payload."""

    def __init__(
        self,
        *,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        code: str = "BAD_REQUEST",
        message: str = "Request could not be processed.",
        details: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def resolve_request_id(request: Request) -> str:
    """Resolve correlation ID across middleware and outer ServerErrorMiddleware boundaries."""
    state_id = getattr(request.state, "request_id", None)
    if isinstance(state_id, str) and state_id:
        return state_id
    ctx_id = request_id_ctx.get()
    if ctx_id:
        return ctx_id
    header_id = validate_request_id(request.headers.get("X-Request-ID"))
    if header_id:
        return header_id
    return uuid.uuid4().hex


def build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct the canonical sanitized JSON error response body."""
    body: dict[str, Any] = {
        "error": {
            "code": code,
            "message": sanitize_text(message),
            "request_id": request_id if request_id is not None else request_id_ctx.get(),
        }
    }
    if details:
        body["error"]["details"] = details
    return body


def _error_response(
    *,
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    req_id = resolve_request_id(request)
    merged_headers = dict(headers) if headers else {}
    merged_headers["X-Request-ID"] = req_id
    return JSONResponse(
        status_code=status_code,
        content=build_error_payload(
            code=code,
            message=message,
            request_id=req_id,
            details=details,
        ),
        headers=merged_headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach consistent exception handlers to the FastAPI application."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return _error_response(
            request=request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "HTTP request failed."
        return _error_response(
            request=request,
            status_code=exc.status_code,
            code=f"HTTP_{exc.status_code}",
            message=detail,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        # Exclude raw 'input' values so accidental secrets are never echoed back.
        fields = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": sanitize_text(str(err.get("msg", "Invalid value."))),
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        return _error_response(
            request=request,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"fields": fields},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = resolve_request_id(request)
        log_token = request_id_ctx.set(req_id)
        try:
            logger.error(
                "Unhandled exception: %s (%s)",
                type(exc).__name__,
                sanitize_text(str(exc)),
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "error_code": "INTERNAL",
                },
            )
        finally:
            request_id_ctx.reset(log_token)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(
                code="INTERNAL_ERROR",
                message="An unexpected internal error occurred.",
                request_id=req_id,
            ),
            headers={"X-Request-ID": req_id},
        )
