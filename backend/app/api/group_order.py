"""Authenticated REST adapters for shared groups."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.commerce import _run_write
from app.core.auth import AuthenticatedUser, get_current_user
from app.core.exceptions import AppError
from app.db.session import REQUIRED_GROUP_TABLES, get_db
from app.schemas.group_order import (
    CreatedGroup,
    GroupInvite,
    GroupMenuLine,
    GroupQuantity,
    GroupSummary,
    GroupVersion,
    GroupView,
)
from app.schemas.menu import DishId
from app.services import group_order


def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def require_group_ordering_schema(db: Annotated[Session, Depends(get_db)]) -> None:
    """Fail closed with HTTP 503 if group ordering endpoints run before migration 0005."""
    try:
        conn = db.connection()
        tables = set(inspect(conn).get_table_names())
        if not REQUIRED_GROUP_TABLES.issubset(tables) or "alembic_version" not in tables:
            raise AppError(
                code="GROUP_ORDERING_UNAVAILABLE",
                message="Group ordering is unavailable until database migration 0005 is applied.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        revs = {
            str(r) for r in conn.execute(text("SELECT version_num FROM alembic_version")).scalars()
        }
        if revs != {"0005_group_ordering"}:
            raise AppError(
                code="GROUP_ORDERING_UNAVAILABLE",
                message="Group ordering is unavailable until database migration 0005 is applied.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
    except SQLAlchemyError as exc:
        raise AppError(
            code="GROUP_ORDERING_UNAVAILABLE",
            message="Group ordering is temporarily unavailable.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc


router = APIRouter(
    prefix="/api/groups",
    tags=["group ordering"],
    dependencies=[Depends(private_response), Depends(require_group_ordering_schema)],
)
Actor = Annotated[AuthenticatedUser, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]


@router.get("")
def groups(actor: Actor, db: Database) -> list[GroupSummary]:
    return group_order.list_groups(db, actor)


@router.post("", status_code=201)
def create(actor: Actor, db: Database) -> CreatedGroup:
    return _run_write(db, lambda: group_order.create_group(db, actor))


@router.post("/join")
def join(payload: GroupInvite, actor: Actor, db: Database) -> GroupView:
    return _run_write(db, lambda: group_order.join_group(db, actor, payload.invitation))


@router.get("/{group_id}")
def group(group_id: UUID, actor: Actor, db: Database) -> GroupView:
    return group_order.get_group(db, group_id, actor)


@router.get("/{group_id}/menu")
def menu(group_id: UUID, actor: Actor, db: Database) -> list[GroupMenuLine]:
    return group_order.group_menu(db, group_id, actor)


@router.patch("/{group_id}/items/{dish_id}")
def selection(
    group_id: UUID, dish_id: DishId, payload: GroupQuantity, actor: Actor, db: Database
) -> GroupView:
    return _run_write(
        db,
        lambda: group_order.set_selection(
            db, group_id, actor, dish_id, payload.quantity, payload.version
        ),
    )


@router.post("/{group_id}/revoke")
def revoke(group_id: UUID, payload: GroupVersion, actor: Actor, db: Database) -> GroupView:
    return _run_write(db, lambda: group_order.revoke_invite(db, group_id, actor, payload.version))


@router.post("/{group_id}/invite")
def invite(group_id: UUID, payload: GroupVersion, actor: Actor, db: Database) -> CreatedGroup:
    return _run_write(db, lambda: group_order.renew_invite(db, group_id, actor, payload.version))


@router.post("/{group_id}/finalize")
def finalize(group_id: UUID, payload: GroupVersion, actor: Actor, db: Database) -> GroupView:
    return _run_write(db, lambda: group_order.finalize_group(db, group_id, actor, payload.version))
