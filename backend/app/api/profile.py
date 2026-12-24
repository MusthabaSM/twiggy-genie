"""Authenticated user profile retrieval and update routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, get_current_user
from app.db.session import get_db
from app.schemas.auth import ProfileResponse, ProfileUpdateRequest
from app.services.auth import build_profile_response, update_profile

router = APIRouter(prefix="/api", tags=["profile"])


@router.get(
    "/profile",
    response_model=ProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve the authenticated user's profile",
)
def read_profile(
    auth_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
) -> ProfileResponse:
    return build_profile_response(auth_user.user, auth_user.profile, auth_user.allergens)


@router.patch(
    "/profile",
    response_model=ProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Update the authenticated user's profile",
)
def patch_profile(
    payload: ProfileUpdateRequest,
    auth_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ProfileResponse:
    return update_profile(db, auth_user, payload)
