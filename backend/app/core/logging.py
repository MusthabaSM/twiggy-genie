"""Sanitized structured JSON logging with per-request correlation IDs."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def validate_request_id(raw_value: str | None) -> str | None:
    """Return a trimmed correlation ID only when it matches the safe character pattern."""
    if not raw_value:
        return None
    stripped = raw_value.strip()
    if _SAFE_REQUEST_ID_RE.match(stripped):
        return stripped
    return None


_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:\s/]+:)([^@\s]+)(@)", re.IGNORECASE),
        r"\1***\3",
    ),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE), r"\1[REDACTED]"),
    (
        re.compile(
            r"""((?:["']?(?:api[_-]?key|password|secret|token|authorization)["']?)\s*[=:]\s*)"""
            r"""("[^"]*"|'[^']*'|[^'"\s,&}]+)""",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[0-9A-Za-z_-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bghp_[0-9A-Za-z]{10,}\b"), "[REDACTED]"),
)


def sanitize_text(text: str) -> str:
    """Scrub credentials, connection passwords, and bearer tokens from log text."""
    sanitized = text
    for pattern, replacement in _REDACTION_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class SecretRedactingFilter(logging.Filter):
    """Logging filter that injects request_id and scrubs secret-like strings."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        try:
            rendered = record.getMessage()
        except (TypeError, ValueError):
            rendered = str(record.msg)
        record.msg = sanitize_text(rendered)
        record.args = ()
        if record.exc_info:
            exc_type = record.exc_info[0]
            record.sanitized_exc_type = exc_type.__name__ if exc_type else None
        return True


class JsonLogFormatter(logging.Formatter):
    """Minimal JSON log formatter suitable for container stdout aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_text(record.getMessage()),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = request_id
        for field in ("method", "path", "status_code", "duration_ms", "error_code"):
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        exc_type = getattr(record, "sanitized_exc_type", None)
        if exc_type:
            payload["exception_type"] = exc_type
        return json.dumps(payload, ensure_ascii=True)


def configure_logging(level: str = "INFO") -> None:
    """Configure sanitized JSON logging on the root logger without duplicating handlers."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(SecretRedactingFilter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level.upper())

    for noisy in ("uvicorn.access", "sqlalchemy.engine"):
        logging.getLogger(noisy).propagate = True
