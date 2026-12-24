"""Shared bearer-token authentication contract reused by HTTP APIs and the MCP server.

Public contract for Codex:
- authenticate_access_token(token: str, db: Session) -> AuthenticatedUser
- get_current_user(authorization: str | None, db: Session) -> AuthenticatedUser
- extract_bearer_token(authorization: str | None) -> str
- hash_access_token(raw_token: str) -> str
- AuthenticatedUser (frozen dataclass with user, profile, allergens, token_id)
- AuthenticationError (AppError with HTTP 401 and WWW-Authenticate: Bearer)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import Depends, Header, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.db.session import get_db
from app.models import AuthToken, User, UserAllergen, UserProfile

_BEARER_HEADER = {"WWW-Authenticate": "Bearer"}


class AuthenticationError(AppError):
    """Raised when bearer authentication is missing, malformed, invalid, expired, or revoked."""

    def __init__(self, message: str = "Authentication required.") -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="UNAUTHENTICATED",
            message=message,
            headers=_BEARER_HEADER,
        )


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Verified identity resolved strictly from an active access token."""

    user: User
    profile: UserProfile
    allergens: tuple[str, ...]
    token_id: UUID

    @property
    def user_id(self) -> UUID:
        return self.user.id

    @property
    def is_eval(self) -> bool:
        return self.user.is_eval

    @property
    def city(self) -> str:
        return self.profile.city

    @property
    def diet(self) -> str:
        return self.profile.diet

    @property
    def default_budget(self) -> Decimal | None:
        return self.profile.default_budget


def hash_access_token(raw_token: str) -> str:
    """Return the lowercase 64-character SHA-256 hex digest of an opaque access token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def extract_bearer_token(authorization: str | None) -> str:
    """Parse an Authorization header expecting exactly 'Bearer <token>'."""
    if not authorization:
        raise AuthenticationError("Missing Authorization bearer token.")
    parts = authorization.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthenticationError("Malformed Authorization header. Expected Bearer token.")
    return parts[1]


def _ensure_utc(value: datetime) -> datetime:
    """Treat naive timestamps (e.g., SQLite test fixtures) as UTC for expiry comparison."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def authenticate_access_token(token: str, db: Session) -> AuthenticatedUser:
    """Validate an opaque bearer token against active auth_tokens rows.

    Returns an AuthenticatedUser containing user, profile, sorted allergen codes, and token_id.
    Raises AuthenticationError (HTTP 401, WWW-Authenticate: Bearer) if missing, empty, unknown,
    revoked, expired, or lacking a profile. Never logs or echoes raw tokens or digests.
    """
    cleaned = token.strip() if isinstance(token, str) else ""
    if not cleaned:
        raise AuthenticationError("Missing access token.")

    digest = hash_access_token(cleaned)
    row = db.execute(
        select(AuthToken, User, UserProfile)
        .join(User, AuthToken.user_id == User.id)
        .join(UserProfile, UserProfile.user_id == User.id)
        .where(AuthToken.token_hash == digest)
    ).one_or_none()

    if row is None:
        raise AuthenticationError("Invalid access token.")

    auth_token, user, profile = row
    if auth_token.revoked_at is not None:
        raise AuthenticationError("Access token has been revoked.")

    if _ensure_utc(auth_token.expires_at) <= datetime.now(UTC):
        raise AuthenticationError("Access token has expired.")

    allergen_codes = tuple(
        sorted(
            db.scalars(
                select(UserAllergen.allergen_code).where(UserAllergen.user_id == user.id)
            ).all()
        )
    )
    return AuthenticatedUser(
        user=user,
        profile=profile,
        allergens=allergen_codes,
        token_id=auth_token.id,
    )


def get_current_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthenticatedUser:
    """FastAPI dependency resolving the authenticated user from the Authorization header."""
    raw_token = extract_bearer_token(authorization)
    return authenticate_access_token(raw_token, db)
