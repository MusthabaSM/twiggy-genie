"""Transaction-scoped shared selections. Writers acquire Group before Cart."""

from collections import Counter
from datetime import datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, hash_access_token
from app.core.exceptions import AppError
from app.models import Cart, Dish, Restaurant
from app.models.group_order import SharedOrder, SharedOrderLine, SharedOrderMember
from app.schemas.group_order import (
    Contribution,
    CreatedGroup,
    GroupLine,
    GroupMenuLine,
    GroupSummary,
    GroupView,
)
from app.schemas.menu import Restrictions
from app.services.cart import (
    compute_locked_cart_context,
    import_shared_selection,
    load_cart_dishes,
    load_cart_order_constraints,
    lock_cart,
    validate_cart,
    validate_shared_selection,
)
from app.services.menu import (
    current_constraints_for_user,
    dietary_issues,
    dish_tags,
    restaurant_by_id,
)
from app.services.orders import ensure_utc, get_database_now
from app.services.pricing import ZERO, effective_budget, line_total

INVITATION_HOURS = 24
MAX_GUESTS = 12
MAX_PORTIONS = 50


def _error(code: str, message: str, status: int = 409) -> AppError:
    return AppError(status_code=status, code=code, message=message)


def _missing() -> AppError:
    return _error("GROUP_NOT_FOUND", "This group or invitation is unavailable.", 404)


def _status(group: SharedOrder, now: datetime):
    if group.imported_at is not None:
        return "imported"
    return "expired" if ensure_utc(group.expires_at) <= now else "open"


def _assert_open(group: SharedOrder, now: datetime) -> None:
    status = _status(group, now)
    if status == "imported":
        raise _error("GROUP_IMPORTED", "This group was already imported into the host cart.")
    if status == "expired":
        raise _error("GROUP_EXPIRED", "This group has expired.", 410)


def _member_group(
    db: Session, group_id: UUID, actor: AuthenticatedUser, *, read: bool = False
) -> tuple[SharedOrder, SharedOrderMember]:
    stmt = (
        select(SharedOrder, SharedOrderMember)
        .join(SharedOrderMember, SharedOrderMember.group_id == SharedOrder.id)
        .where(SharedOrder.id == group_id, SharedOrderMember.user_id == actor.user_id)
    )
    if read:
        stmt = stmt.with_for_update(read=True, of=SharedOrder)
    row = db.execute(stmt).one_or_none()
    if row is None:
        raise _missing()
    return row[0], row[1]


def _claim(db: Session, group: SharedOrder, expected: int) -> datetime:
    """Take the write lock and compare the revision in one SQL operation."""
    _assert_open(group, get_database_now(db))
    changed = db.execute(
        update(SharedOrder)
        .where(
            SharedOrder.id == group.id,
            SharedOrder.version == expected,
            SharedOrder.imported_at.is_(None),
        )
        .values(version=SharedOrder.version + 1),
        execution_options={"synchronize_session": False},
    )
    if changed.rowcount != 1:
        raise _error(
            "GROUP_CHANGED", "The group changed. Refresh and review the latest selections."
        )
    db.refresh(group)
    now = get_database_now(db)
    _assert_open(group, now)
    return now


def _host(group: SharedOrder, actor: AuthenticatedUser) -> None:
    if group.host_id != actor.user_id:
        raise _error("GROUP_HOST_REQUIRED", "Only the host can do that.", 403)


def _summary(
    group: SharedOrder, name: str, actor: AuthenticatedUser, now: datetime
) -> GroupSummary:
    return GroupSummary(
        id=group.id,
        restaurant_name=name,
        version=group.version,
        expires_at=ensure_utc(group.expires_at),
        status=_status(group, now),
        is_host=group.host_id == actor.user_id,
        invitation_revoked=group.revoked_at is not None,
    )


def _view(db: Session, group: SharedOrder, actor: AuthenticatedUser, slot: int) -> GroupView:
    name = db.scalar(select(Restaurant.name).where(Restaurant.id == group.restaurant_id))
    rows = db.execute(
        select(SharedOrderMember.slot, SharedOrderLine, Dish.name)
        .outerjoin(
            SharedOrderLine,
            (SharedOrderLine.group_id == SharedOrderMember.group_id)
            & (SharedOrderLine.user_id == SharedOrderMember.user_id),
        )
        .outerjoin(Dish, Dish.id == SharedOrderLine.dish_id)
        .where(SharedOrderMember.group_id == group.id)
        .order_by(SharedOrderMember.slot, SharedOrderLine.dish_id)
    )
    by_slot: dict[int, Contribution] = {}
    for member_slot, line, dish_name in rows:
        contribution = by_slot.setdefault(
            member_slot, Contribution(slot=member_slot, items=[], subtotal=ZERO)
        )
        if line is not None:
            subtotal = line_total(line.unit_price, line.quantity)
            contribution.items.append(
                GroupLine(
                    dish_id=line.dish_id,
                    name=dish_name,
                    quantity=line.quantity,
                    unit_price=line.unit_price,
                    subtotal=subtotal,
                )
            )
            contribution.subtotal += subtotal
    contributions = list(by_slot.values())
    return GroupView(
        **_summary(group, name, actor, get_database_now(db)).model_dump(),
        restaurant_id=group.restaurant_id,
        my_slot=slot,
        contributions=contributions,
        total=sum((entry.subtotal for entry in contributions), ZERO),
    )


def list_groups(db: Session, actor: AuthenticatedUser) -> list[GroupSummary]:
    rows = db.execute(
        select(SharedOrder, Restaurant.name)
        .join(SharedOrderMember, SharedOrderMember.group_id == SharedOrder.id)
        .join(Restaurant, Restaurant.id == SharedOrder.restaurant_id)
        .where(SharedOrderMember.user_id == actor.user_id)
        .order_by(SharedOrder.created_at.desc(), SharedOrder.id.desc())
        .limit(25)
    )
    now = get_database_now(db)
    return [_summary(group, name, actor, now) for group, name in rows]


def get_group(db: Session, group_id: UUID, actor: AuthenticatedUser) -> GroupView:
    group, member = _member_group(db, group_id, actor, read=True)
    return _view(db, group, actor, member.slot)


def create_group(db: Session, actor: AuthenticatedUser) -> CreatedGroup:
    cart = lock_cart(db, actor)
    snapshot, _, shop, _, _ = compute_locked_cart_context(db, actor, cart)
    if cart is None or shop is None or snapshot.is_empty:
        raise _error("GROUP_CART_EMPTY", "Add an item to your cart before starting a group.")
    validate_cart(snapshot)
    if any(line.quantity > MAX_PORTIONS for line in snapshot.items):
        raise _error("INVALID_QUANTITY", "Use at most 50 portions per dish in a group.")
    invitation = token_urlsafe(32)
    group = SharedOrder(
        host_id=actor.user_id,
        restaurant_id=shop.id,
        cart_id=cart.id,
        cart_version=cart.version,
        invite_digest=hash_access_token(invitation),
        expires_at=get_database_now(db) + timedelta(hours=INVITATION_HOURS),
    )
    db.add(group)
    db.flush()
    db.add(SharedOrderMember(group_id=group.id, user_id=actor.user_id, slot=0))
    db.flush()
    db.add_all(
        [
            SharedOrderLine(
                group_id=group.id,
                user_id=actor.user_id,
                restaurant_id=shop.id,
                dish_id=line.dish_id,
                quantity=line.quantity,
                unit_price=line.unit_price,
            )
            for line in snapshot.items
        ]
    )
    db.flush()
    return CreatedGroup(group=_view(db, group, actor, 0), invitation=invitation)


def join_group(db: Session, actor: AuthenticatedUser, invitation: str) -> GroupView:
    group = db.scalar(
        select(SharedOrder).where(SharedOrder.invite_digest == hash_access_token(invitation))
    )
    if group is None:
        raise _missing()
    _assert_open(group, get_database_now(db))
    if group.revoked_at is not None:
        raise _error("INVITATION_REVOKED", "The host revoked this invitation.", 410)
    member = db.get(SharedOrderMember, (group.id, actor.user_id))
    if member is not None:
        return _view(db, group, actor, member.slot)
    _claim(db, group, group.version)
    slot = (
        max(
            db.scalars(select(SharedOrderMember.slot).where(SharedOrderMember.group_id == group.id))
        )
        + 1
    )
    if slot > MAX_GUESTS:
        raise _error("GROUP_FULL", "This group has reached its guest limit.")
    db.add(SharedOrderMember(group_id=group.id, user_id=actor.user_id, slot=slot))
    db.flush()
    return _view(db, group, actor, slot)


def revoke_invite(db: Session, group_id: UUID, actor: AuthenticatedUser, version: int) -> GroupView:
    group, member = _member_group(db, group_id, actor)
    _host(group, actor)
    group.revoked_at = _claim(db, group, version)
    db.flush()
    return _view(db, group, actor, member.slot)


def renew_invite(
    db: Session, group_id: UUID, actor: AuthenticatedUser, version: int
) -> CreatedGroup:
    group, member = _member_group(db, group_id, actor)
    _host(group, actor)
    _claim(db, group, version)
    invitation = token_urlsafe(32)
    group.invite_digest = hash_access_token(invitation)
    group.revoked_at = None
    db.flush()
    return CreatedGroup(group=_view(db, group, actor, member.slot), invitation=invitation)


def _anchor(db: Session, group: SharedOrder, *, shared: bool) -> Cart:
    cart = db.scalar(
        select(Cart)
        .where(Cart.id == group.cart_id, Cart.user_id == group.host_id)
        .with_for_update(read=shared)
        .execution_options(populate_existing=True)
    )
    if (
        cart is None
        or cart.version != group.cart_version
        or cart.restaurant_id != group.restaurant_id
    ):
        raise _error(
            "GROUP_CART_CHANGED", "The host cart changed. Start a new group from the current cart."
        )
    return cart


def _lines(db: Session, group: SharedOrder) -> list[SharedOrderLine]:
    return list(db.scalars(select(SharedOrderLine).where(SharedOrderLine.group_id == group.id)))


def _member_constraints(db: Session, user_id: UUID):
    return current_constraints_for_user(db, user_id, Restrictions())


def group_menu(db: Session, group_id: UUID, actor: AuthenticatedUser) -> list[GroupMenuLine]:
    group, _ = _member_group(db, group_id, actor, read=True)
    _assert_open(group, get_database_now(db))
    cart = _anchor(db, group, shared=True)
    host_order = load_cart_order_constraints(cart)
    host_rules = current_constraints_for_user(
        db,
        group.host_id,
        Restrictions(
            budget=host_order.budget,
            diet=host_order.diet,
            exclude_allergens=host_order.exclude_allergens,
        ),
    )
    own_rules = _member_constraints(db, actor.user_id)
    shop = restaurant_by_id(db, group.restaurant_id)
    dishes = list(db.scalars(select(Dish).where(Dish.restaurant_id == shop.id).order_by(Dish.id)))
    tags = dish_tags(db, [dish.id for dish in dishes])
    budget = effective_budget(own_rules.budget, host_rules.budget)
    menu = []
    for dish in dishes:
        reasons = dietary_issues(own_rules.policy, dish, tags[dish.id])
        reasons.extend(dietary_issues(host_rules.policy, dish, tags[dish.id]))
        if not shop.is_open:
            reasons.append("CLOSED_RESTAURANT")
        if budget is not None and dish.price > budget:
            reasons.append("BUDGET_EXCEEDED")
        menu.append(
            GroupMenuLine(
                dish_id=dish.id,
                name=dish.name,
                price=dish.price,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                allergens=tags[dish.id],
                blocked_reasons=list(dict.fromkeys(reasons)),
            )
        )
    return menu


def _validate_participant(
    db: Session, rows: list[SharedOrderLine], dishes: dict[str, Dish]
) -> None:
    if not rows:
        return
    rules = _member_constraints(db, rows[0].user_id)
    tags = dish_tags(db, [row.dish_id for row in rows])
    total = ZERO
    for row in rows:
        dish = dishes[row.dish_id]
        issues = dietary_issues(rules.policy, dish, tags[dish.id])
        if issues:
            raise _error(issues[0], "A selection conflicts with a participant’s food restrictions.")
        total += line_total(dish.price, row.quantity)
    if rules.budget is not None and total > rules.budget:
        raise _error("BUDGET_EXCEEDED", "A contribution exceeds its participant’s budget.")


def _counts(lines: list[SharedOrderLine]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for line in lines:
        counts[line.dish_id] += line.quantity
    return dict(counts)


def _without_private_details(action):
    """Report host constraints without disclosing private cap, deadline or profile data."""
    try:
        return action()
    except AppError as error:
        raise _error(error.code, error.message, error.status_code) from None


def set_selection(
    db: Session, group_id: UUID, actor: AuthenticatedUser, dish_id: str, quantity: int, version: int
) -> GroupView:
    group, member = _member_group(db, group_id, actor)
    if member.slot == 0:
        raise _error("GROUP_HOST_CART", "The host contribution comes from the original cart.")
    _claim(db, group, version)
    cart = _anchor(db, group, shared=True)
    key = (group.id, actor.user_id, dish_id)
    current = db.get(SharedOrderLine, key)
    if quantity == 0:
        if current is not None:
            db.delete(current)
    else:
        dish = load_cart_dishes(db, {dish_id})[dish_id]
        if dish.restaurant_id != group.restaurant_id:
            raise _error("CROSS_RESTAURANT_CART", "Choose a dish from the group restaurant.")
        if current is None:
            current = SharedOrderLine(
                group_id=group.id,
                user_id=actor.user_id,
                restaurant_id=group.restaurant_id,
                dish_id=dish_id,
                quantity=quantity,
                unit_price=dish.price,
            )
            db.add(current)
        else:
            current.quantity = quantity
            current.unit_price = dish.price
        db.flush()
        rows = _lines(db, group)
        counts = _counts(rows)
        dishes = load_cart_dishes(db, set(counts))
        _validate_participant(db, [line for line in rows if line.user_id == actor.user_id], dishes)
        shop = restaurant_by_id(db, group.restaurant_id)
        _without_private_details(lambda: validate_shared_selection(db, cart, shop, counts, dishes))
    db.flush()
    return _view(db, group, actor, member.slot)


def finalize_group(
    db: Session, group_id: UUID, actor: AuthenticatedUser, version: int
) -> GroupView:
    group, member = _member_group(db, group_id, actor)
    _host(group, actor)
    _claim(db, group, version)
    cart = _anchor(db, group, shared=False)
    lines = _lines(db, group)
    members: dict[UUID, list[SharedOrderLine]] = {}
    for line in lines:
        members.setdefault(line.user_id, []).append(line)
    if len(members) < 2:
        raise _error("GROUP_EMPTY", "Wait for at least one guest selection before importing.")
    counts = _counts(lines)
    dishes = load_cart_dishes(db, set(counts))
    if any(line.unit_price != dishes[line.dish_id].price for line in lines):
        raise _error(
            "GROUP_PRICE_CHANGED",
            "A dish price changed. Ask guests to reselect or start a new group.",
        )
    for user_id in sorted(members):
        _validate_participant(db, members[user_id], dishes)
    shop = restaurant_by_id(db, group.restaurant_id)
    now = get_database_now(db)
    _assert_open(group, now)
    _without_private_details(lambda: import_shared_selection(db, actor, cart, shop, counts, dishes))
    group.imported_at = now
    db.flush()
    return _view(db, group, actor, member.slot)
