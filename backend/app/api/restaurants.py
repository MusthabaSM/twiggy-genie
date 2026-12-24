"""Thin authenticated REST adapter for restaurant discovery."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.exceptions import AppError
from app.db.session import get_db
from app.schemas.search import SearchInput, SearchResult
from app.services.search import search_restaurants

router = APIRouter(tags=["restaurants"])


@router.get("/api/restaurants")
def restaurants(
    filters: Annotated[SearchInput, Query()],
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> SearchResult:
    try:
        return search_restaurants(db, user, filters)
    except Exception:
        raise AppError(
            status_code=503,
            code="SEARCH_UNAVAILABLE",
            message="Restaurant search unavailable. Retry shortly.",
        ) from None
