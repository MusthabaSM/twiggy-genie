"""Authentication, profile management, eval-token issuance, and rate-limiting services."""

from __future__ import annotations

import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from fastapi import Request, status
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, AuthenticationError, hash_access_token
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.locations import resolve_coordinates
from app.models import Allergen, AuthToken, User, UserAllergen, UserProfile
from app.schemas.auth import (
    AuthResponse,
    EvalTokenRequest,
    LoginRequest,
    ProfileResponse,
    ProfileUpdateRequest,
    SignupRequest,
)

# Explicit Argon2id password hashing (OWASP recommended parameters via pwdlib).
_password_hasher = PasswordHash((Argon2Hasher(),))
# Precomputed hash used on unknown-email login attempts to reduce timing enumeration.
_DUMMY_PASSWORD_HASH = _password_hasher.hash("dummy-timing-equalizer-not-a-real-password")


class SlidingWindowRateLimiter:
    """Simple thread-safe in-memory per-key sliding-window limiter (single-process scope)."""

    def __init__(self, window_seconds: int = 60) -> None:
        self._window = window_seconds
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._last_sweep: float = 0.0

    def _evict_expired(self, now: float, cutoff: float) -> None:
        if now - self._last_sweep < self._window and len(self._events) < 256:
            return
        stale_keys = [
            key for key, items in self._events.items() if not items or items[-1] <= cutoff
        ]
        for key in stale_keys:
            del self._events[key]
        self._last_sweep = now

    def check(self, key: str, max_requests: int) -> None:
        if max_requests <= 0:
            return
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            self._evict_expired(now, cutoff)
            bucket = self._events[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                raise AppError(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    code="RATE_LIMITED",
                    message="Too many requests. Please try again shortly.",
                    headers={"Retry-After": str(self._window)},
                )
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._last_sweep = 0.0


rate_limiter = SlidingWindowRateLimiter(window_seconds=60)


def client_rate_limit_key(request: Request, scope: str) -> str:
    host = request.client.host if request.client and request.client.host else "unknown"
    return f"{scope}:{host}"


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _password_hasher.verify(password, password_hash)


def _issue_access_token(db: Session, user_id, ttl_hours: int) -> tuple[str, datetime]:
    """Generate a cryptographically random opaque token and persist only its SHA-256 digest."""
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)
    db.add(
        AuthToken(
            user_id=user_id,
            token_hash=hash_access_token(raw_token),
            expires_at=expires_at,
        )
    )
    return raw_token, expires_at


def _validated_allergens(db: Session, allergens: list[str]) -> list[str]:
    unique_codes: list[str] = []
    seen: set[str] = set()
    for code in allergens:
        normalized = code.strip().lower()
        if normalized not in seen:
            seen.add(normalized)
            unique_codes.append(normalized)

    if not unique_codes:
        return []

    existing = set(db.scalars(select(Allergen.code).where(Allergen.code.in_(unique_codes))).all())
    missing = [code for code in unique_codes if code not in existing]
    if missing:
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="UNKNOWN_ALLERGEN",
            message="One or more allergen codes are not recognized.",
            details={"unknown_allergens": missing},
        )
    return unique_codes


def build_profile_response(
    user: User,
    profile: UserProfile,
    allergens: list[str] | tuple[str, ...],
) -> ProfileResponse:
    lat_float = float(profile.lat) if profile.lat is not None else None
    lng_float = float(profile.lng) if profile.lng is not None else None
    coord, used_fallback = resolve_coordinates(profile.city, lat=lat_float, lng=lng_float)
    return ProfileResponse(
        user_id=user.id,
        email=user.email,
        is_eval=user.is_eval,
        full_name=profile.full_name,
        address=profile.address,
        city=profile.city,
        lat=profile.lat,
        lng=profile.lng,
        effective_lat=coord.lat,
        effective_lng=coord.lng,
        uses_fallback_coordinates=used_fallback,
        diet=profile.diet,  # type: ignore[arg-type]
        allergens=sorted(allergens),
        default_budget=profile.default_budget,
    )


def signup_user(db: Session, payload: SignupRequest) -> AuthResponse:
    email = normalize_email(str(payload.email))
    allergen_codes = _validated_allergens(db, list(payload.allergens))

    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        is_eval=False,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="EMAIL_EXISTS",
            message="An account with this email already exists.",
        ) from exc

    profile = UserProfile(
        user_id=user.id,
        full_name=payload.full_name.strip() if payload.full_name else None,
        address=payload.address.strip() if payload.address else None,
        city=payload.city,
        lat=payload.lat,
        lng=payload.lng,
        diet=payload.diet,
        default_budget=payload.default_budget,
    )
    db.add(profile)
    for code in allergen_codes:
        db.add(UserAllergen(user_id=user.id, allergen_code=code))

    raw_token, expires_at = _issue_access_token(db, user.id, settings.auth_token_ttl_hours)
    db.commit()
    db.refresh(user)
    db.refresh(profile)

    return AuthResponse(
        token=raw_token,
        expires_at=expires_at,
        profile=build_profile_response(user, profile, allergen_codes),
    )


def login_user(db: Session, payload: LoginRequest) -> AuthResponse:
    email = normalize_email(str(payload.email))
    row = db.execute(
        select(User, UserProfile)
        .join(UserProfile, UserProfile.user_id == User.id)
        .where(User.email == email, User.is_eval.is_(False))
    ).one_or_none()

    if row is None or row[0].password_hash is None:
        verify_password(payload.password, _DUMMY_PASSWORD_HASH)
        raise AuthenticationError("Invalid email or password.")

    user, profile = row
    if not verify_password(payload.password, user.password_hash):
        raise AuthenticationError("Invalid email or password.")

    allergen_codes = sorted(
        db.scalars(select(UserAllergen.allergen_code).where(UserAllergen.user_id == user.id)).all()
    )
    raw_token, expires_at = _issue_access_token(db, user.id, settings.auth_token_ttl_hours)
    db.commit()

    return AuthResponse(
        token=raw_token,
        expires_at=expires_at,
        profile=build_profile_response(user, profile, allergen_codes),
    )


def logout_token(db: Session, auth_user: AuthenticatedUser) -> None:
    token_row = db.get(AuthToken, auth_user.token_id)
    if token_row is not None and token_row.revoked_at is None:
        token_row.revoked_at = datetime.now(UTC)
        db.commit()


def create_eval_user_token(db: Session, payload: EvalTokenRequest) -> str:
    """Create a fresh, isolated evaluation user and return a single opaque bearer token."""
    allergen_codes = _validated_allergens(db, list(payload.allergens))
    budget = payload.budget if payload.budget is not None else settings.eval_default_budget

    user = User(email=None, password_hash=None, is_eval=True)
    db.add(user)
    db.flush()

    profile = UserProfile(
        user_id=user.id,
        full_name=payload.full_name.strip() if payload.full_name else None,
        address=payload.address.strip() if payload.address else None,
        city=payload.city,
        lat=payload.lat,
        lng=payload.lng,
        diet=payload.diet,
        default_budget=budget,
    )
    db.add(profile)
    for code in allergen_codes:
        db.add(UserAllergen(user_id=user.id, allergen_code=code))

    raw_token, _expires_at = _issue_access_token(db, user.id, settings.eval_token_ttl_hours)
    db.commit()
    return raw_token


def update_profile(
    db: Session,
    auth_user: AuthenticatedUser,
    payload: ProfileUpdateRequest,
) -> ProfileResponse:
    """Update only the authenticated user's own profile and allergen links."""
    fields = payload.model_fields_set
    for required_field in ("city", "diet"):
        if required_field in fields and getattr(payload, required_field) is None:
            raise AppError(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="VALIDATION_ERROR",
                message=f"Field '{required_field}' cannot be null.",
            )

    stmt = (
        select(UserProfile)
        .where(UserProfile.user_id == auth_user.user_id)
        .execution_options(populate_existing=True)
    )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        # Serialize allergen-only updates with checkout/menu UserProfile FOR SHARE locks.
        stmt = stmt.with_for_update()
    profile = db.scalar(stmt)
    if profile is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="PROFILE_NOT_FOUND",
            message="User profile not found.",
        )

    if "full_name" in fields:
        profile.full_name = payload.full_name.strip() if payload.full_name else None
    if "address" in fields:
        profile.address = payload.address.strip() if payload.address else None
    if "city" in fields and payload.city is not None:
        profile.city = payload.city
    if "lat" in fields and "lng" in fields:
        profile.lat = payload.lat
        profile.lng = payload.lng
    if "diet" in fields and payload.diet is not None:
        profile.diet = payload.diet
    if "default_budget" in fields:
        profile.default_budget = payload.default_budget

    if "allergens" in fields:
        if payload.allergens is None:
            raise AppError(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="VALIDATION_ERROR",
                message="Field 'allergens' must be a list of allergen codes.",
            )
        new_codes = _validated_allergens(db, list(payload.allergens))
        db.execute(delete(UserAllergen).where(UserAllergen.user_id == auth_user.user_id))
        for code in new_codes:
            db.add(UserAllergen(user_id=auth_user.user_id, allergen_code=code))
        allergen_codes = new_codes
    else:
        allergen_codes = list(auth_user.allergens)

    db.commit()
    db.refresh(profile)
    return build_profile_response(auth_user.user, profile, allergen_codes)
