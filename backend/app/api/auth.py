"""Authentication and evaluation token HTTP routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.config import settings
from app.db.session import get_db
from app.schemas.auth import (
    AuthResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    LogoutResponse,
    SignupRequest,
)
from app.services.auth import (
    client_rate_limit_key,
    create_eval_user_token,
    login_user,
    logout_token,
    rate_limiter,
    signup_user,
)

router = APIRouter(prefix="/api", tags=["auth"])


@router.post(
    "/auth/signup",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new user account and profile",
)
def signup(
    payload: SignupRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthResponse:
    rate_limiter.check(
        client_rate_limit_key(request, "auth_signup"),
        settings.auth_rate_limit_per_minute,
    )
    return signup_user(db, payload)


@router.post(
    "/auth/login",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate with email and password",
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthResponse:
    rate_limiter.check(
        client_rate_limit_key(request, "auth_login"),
        settings.auth_rate_limit_per_minute,
    )
    return login_user(db, payload)


@router.post(
    "/auth/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke the active bearer token",
)
def logout(
    auth_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> LogoutResponse:
    logout_token(db, auth_user)
    return LogoutResponse()


@router.post(
    "/eval/token",
    response_model=EvalTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Issue a bearer token for a fresh evaluation user",
)
def issue_eval_token(
    payload: EvalTokenRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> EvalTokenResponse:
    rate_limiter.check(
        client_rate_limit_key(request, "eval_token"),
        settings.eval_token_rate_limit_per_minute,
    )
    token = create_eval_user_token(db, payload)
    return EvalTokenResponse(token=token)
