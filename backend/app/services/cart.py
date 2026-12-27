"""One caller-owned transaction per cart command. Always lock Cart before checkout rows."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, AuthenticationError
from app.core.exceptions import AppError
from app.models import Cart, CartItem, Dish, Restaurant, User
from app.schemas.cart import (
    MAX_QUANTITY,
    CartLine,
    CartMutationInput,
    CartMutationResult,
    CartSnapshot,
    OrderConstraints,
    ViewCartInput,
)
from app.schemas.menu import Restrictions
from app.services.dietary_policy import TYPES
from app.services.eta import cart_eta_minutes
from app.services.menu import (
    Constraints,
    current_constraints,
    current_constraints_for_user,
    delivery_info,
    dietary_issues,
    dish_tags,
    restaurant_by_id,
)
from app.services.pricing import calculate_totals, effective_budget, line_total


def _normalize_allergens(codes: list[str] | tuple[str, ...] | None) -> list[str]:
    if not codes:
        return []
    return sorted({code.strip().lower() for code in codes if code and code.strip()})


def _stricter_diet(first: str | None, second: str | None) -> str | None:
    if not first:
        return second
    if not second:
        return first
    if first == "jain" or second == "jain":
        return "jain"
    allowed = TYPES[first] & TYPES[second]
    for candidate in ("veg", "eggetarian", "nonveg"):
        if TYPES[candidate] == allowed:
            return candidate
    return "veg"


def load_cart_order_constraints(cart: Cart | None) -> OrderConstraints:
    """Read persisted order-specific constraints from a cart row without mutating DB."""
    if cart is None:
        return OrderConstraints()
    budget = (
        Decimal(str(cart.constraint_budget)).quantize(Decimal("0.01"))
        if cart.constraint_budget is not None
        else None
    )
    return OrderConstraints(
        budget=budget,
        diet=cart.constraint_diet,  # type: ignore[arg-type]
        exclude_allergens=_normalize_allergens(cart.constraint_excluded_allergens),  # type: ignore[arg-type]
        max_eta_minutes=cart.constraint_max_eta_minutes,
        preferences=cart.constraint_preferences,
    )


def _merge_order_constraints(
    existing: OrderConstraints,
    *,
    budget: Decimal | None = None,
    diet: str | None = None,
    exclude_allergens: list[str] | None = None,
    max_eta_minutes: int | None = None,
    preferences: str | None = None,
    replace: bool = False,
) -> OrderConstraints:
    """Combine temporary order constraints strictly (default) or replace them explicitly."""
    incoming_allergens = _normalize_allergens(exclude_allergens)
    clean_pref = preferences.strip() if preferences and preferences.strip() else None
    if replace:
        return OrderConstraints(
            budget=budget,
            diet=diet,  # type: ignore[arg-type]
            exclude_allergens=incoming_allergens,  # type: ignore[arg-type]
            max_eta_minutes=max_eta_minutes,
            preferences=clean_pref,
        )
    merged_eta = min(
        (v for v in (existing.max_eta_minutes, max_eta_minutes) if v is not None),
        default=None,
    )
    return OrderConstraints(
        budget=effective_budget(existing.budget, budget),
        diet=_stricter_diet(existing.diet, diet),  # type: ignore[arg-type]
        exclude_allergens=_normalize_allergens([*existing.exclude_allergens, *incoming_allergens]),  # type: ignore[arg-type]
        max_eta_minutes=merged_eta,
        preferences=clean_pref if clean_pref is not None else existing.preferences,
    )


def _apply_constraints_to_cart(cart: Cart, constraints: OrderConstraints) -> None:
    cart.constraint_budget = constraints.budget
    cart.constraint_diet = constraints.diet
    cart.constraint_excluded_allergens = (
        list(constraints.exclude_allergens) if constraints.exclude_allergens else None
    )
    cart.constraint_max_eta_minutes = constraints.max_eta_minutes
    cart.constraint_preferences = constraints.preferences


def _has_any_order_constraint(constraints: OrderConstraints) -> bool:
    return any(
        (
            constraints.budget is not None,
            constraints.diet is not None,
            bool(constraints.exclude_allergens),
            constraints.max_eta_minutes is not None,
            constraints.preferences is not None,
        )
    )


def lock_cart(db: Session, user: AuthenticatedUser, *, read_only: bool = False) -> Cart | None:
    """Serialize writers, including the no-parent-yet case at PostgreSQL READ COMMITTED."""
    stmt = (
        select(Cart)
        .where(Cart.user_id == user.user_id)
        .with_for_update(read=read_only)
        .execution_options(populate_existing=True)
    )
    cart = db.scalar(stmt)
    if cart is None and not read_only:
        # A missing cart cannot be row-locked. Serialize creators on the stable owner,
        # then recheck in a fresh statement after any competing INSERT commits.
        if db.scalar(select(User.id).where(User.id == user.user_id).with_for_update()) is None:
            raise AuthenticationError()
        cart = db.scalar(stmt)
    return cart


def load_cart_lines(db: Session, cart: Cart | None) -> dict[str, CartItem]:
    """Load current CartItem rows for a cart, bypassing stale ORM identity-map values."""
    if cart is None:
        return {}
    return {
        line.dish_id: line
        for line in db.scalars(
            select(CartItem)
            .where(CartItem.cart_id == cart.id)
            .execution_options(populate_existing=True)
        )
    }


def _lines(db: Session, cart: Cart | None) -> dict[str, CartItem]:
    return load_cart_lines(db, cart)


def load_cart_dishes(db: Session, ids: set[str]) -> dict[str, Dish]:
    """Lock and return canonical Dish rows for checkout/cart calculations."""
    if not ids:
        return {}
    dishes = {
        dish.id: dish
        for dish in db.scalars(
            select(Dish)
            .where(Dish.id.in_(ids))
            .order_by(Dish.id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    }
    if dishes.keys() != ids:
        raise AppError(status_code=404, code="NOT_FOUND", message="Dish not found.")
    return dishes


def _catalogue(db: Session, ids: set[str]) -> dict[str, Dish]:
    return load_cart_dishes(db, ids)


def _snapshot(
    db: Session,
    cart: Cart | None,
    shop: Restaurant | None,
    counts: dict[str, int],
    dishes: dict[str, Dish],
    rules: Constraints,
    order_constraints: OrderConstraints,
) -> CartSnapshot:
    issues, travel, fallback = delivery_info(shop, rules.profile) if shop else ([], None, False)
    tags = dish_tags(db, counts.keys())
    items = []
    for key, qty in sorted(counts.items()):
        dish = dishes[key]
        if not shop or dish.restaurant_id != shop.id:
            raise AppError(
                status_code=409, code="CROSS_RESTAURANT_CART", message="Cart restaurant mismatch."
            )
        blocked = dietary_issues(rules.policy, dish, tags[key])
        issues.extend(blocked)
        items.append(
            CartLine(
                dish_id=key,
                name=dish.name,
                quantity=qty,
                unit_price=dish.price,
                line_total=line_total(dish.price, qty),
                prep_minutes=dish.prep_minutes,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                allergens=tags[key],
                spice_level=dish.spice_level,
                blocked_reasons=blocked,
            )
        )
    totals = calculate_totals((item.unit_price, item.quantity) for item in items)
    total = totals.payable_total
    remaining = rules.budget - total if rules.budget is not None else None
    if remaining is not None and remaining < 0:
        issues.append("BUDGET_EXCEEDED")
    if total >= Decimal("1000000000000"):  # NUMERIC(14,2) checkout snapshots
        issues.append("INVALID_QUANTITY")
    eta = (
        cart_eta_minutes(((item.prep_minutes, item.quantity) for item in items), travel)
        if items and travel is not None
        else None
    )
    if (
        eta is not None
        and order_constraints.max_eta_minutes is not None
        and eta > order_constraints.max_eta_minutes
    ):
        issues.append("ETA_EXCEEDED")
    return CartSnapshot(
        cart_id=cart.id if cart else None,
        version=cart.version if cart else 0,
        restaurant_id=shop.id if shop else None,
        restaurant_name=shop.name if shop else None,
        is_open=shop.is_open if shop else None,
        items=items,
        is_empty=not items,
        subtotal=totals.subtotal,
        delivery_fee=totals.delivery_fee,
        platform_fee=totals.platform_fee,
        tax=totals.tax,
        total=total,
        effective_budget=rules.budget,
        remaining_budget=remaining,
        eta_minutes=eta,
        uses_city_fallback=fallback,
        compatible_with_profile=not issues,
        constraint_issues=list(dict.fromkeys(issues)),
        order_constraints=order_constraints,
    )


def compute_locked_cart_context(
    db: Session,
    user: AuthenticatedUser,
    cart: Cart | None,
    *,
    overlay: ViewCartInput | None = None,
) -> tuple[CartSnapshot, Constraints, Restaurant | None, dict[str, CartItem], dict[str, Dish]]:
    """Compute live cart snapshot using an already-locked Cart row (reused by checkout)."""
    persisted = load_cart_order_constraints(cart)
    effective_order = (
        _merge_order_constraints(
            persisted,
            budget=overlay.budget,
            diet=overlay.diet,
            exclude_allergens=overlay.exclude_allergens,
            max_eta_minutes=overlay.max_eta_minutes,
            preferences=overlay.preferences,
            replace=False,
        )
        if overlay is not None
        else persisted
    )
    rules = current_constraints(
        db,
        user,
        Restrictions(
            budget=effective_order.budget,
            diet=effective_order.diet,
            exclude_allergens=effective_order.exclude_allergens,
        ),
    )
    lines = load_cart_lines(db, cart)
    counts = {key: line.quantity for key, line in lines.items()}
    dishes = load_cart_dishes(db, set(counts))
    shop = restaurant_by_id(db, cart.restaurant_id) if cart and cart.restaurant_id else None
    snapshot = _snapshot(db, cart, shop, counts, dishes, rules, effective_order)
    return snapshot, rules, shop, lines, dishes


def view_cart(
    db: Session, user: AuthenticatedUser, input: ViewCartInput | None = None
) -> CartSnapshot:
    cart = lock_cart(db, user, read_only=True)
    snapshot, _, _, _, _ = compute_locked_cart_context(db, user, cart, overlay=input)
    return snapshot


def validate_cart(snapshot: CartSnapshot) -> None:
    """Reject a freshly computed, server-side snapshot with outstanding constraints."""
    if not snapshot.constraint_issues:
        return
    issue = snapshot.constraint_issues[0]
    messages = {
        "CLOSED_RESTAURANT": "The restaurant is closed.",
        "CITY_MISMATCH": "Restaurant must be in the delivery city.",
        "INVALID_LOCATION": "Check delivery coordinates.",
        "DIET_VIOLATION": "A dish conflicts with dietary requirements.",
        "ALLERGEN_VIOLATION": "A dish has an excluded allergen.",
        "BUDGET_EXCEEDED": "The proposed cart exceeds the applicable budget.",
        "ETA_EXCEEDED": "Estimated delivery time exceeds the requested delivery deadline.",
        "INVALID_QUANTITY": "Quantity makes this total too large for checkout.",
    }
    details: dict[str, object] = {
        "issues": snapshot.constraint_issues,
        "dish_ids": [item.dish_id for item in snapshot.items if item.blocked_reasons],
    }
    if issue == "BUDGET_EXCEEDED":
        details.update(
            projected_total=str(snapshot.total),
            budget=str(snapshot.effective_budget),
            over_by=str(-snapshot.remaining_budget),
        )
    elif issue == "ETA_EXCEEDED":
        details.update(
            estimated_eta_minutes=snapshot.eta_minutes,
            max_eta_minutes=snapshot.order_constraints.max_eta_minutes,
        )
    raise AppError(status_code=409, code=issue, message=messages[issue], details=details)


def _project(before: dict[str, int], command: CartMutationInput) -> dict[str, int]:
    if command.mode == "clear":
        return {}
    if command.mode == "set_constraints":
        return before.copy()
    counts = before.copy()
    key = command.dish_id
    qty = command.quantity
    if command.mode == "remove" or qty == 0:
        counts.pop(key, None)
        return counts
    if command.mode == "replace":
        if command.replace_dish_id not in counts:
            raise AppError(status_code=404, code="NOT_FOUND", message="Original line not in cart.")
        old = counts.pop(command.replace_dish_id)
        qty = qty if qty is not None else old
    if command.mode != "set":
        qty = counts.get(key, 0) + (qty if qty is not None else 1)
    if type(qty) is not int or not 1 <= qty <= MAX_QUANTITY:
        raise AppError(code="INVALID_QUANTITY", message="Quantity is outside the integer range.")
    counts[key] = qty
    return counts


def _persist(
    db: Session,
    user: AuthenticatedUser,
    cart: Cart | None,
    lines: dict[str, CartItem],
    counts: dict[str, int],
    restaurant_id: str | None,
    order_constraints: OrderConstraints,
) -> Cart:
    # Composite FKs require old lines gone before unbinding, parent bound before inserts.
    for key in lines.keys() - counts.keys():
        db.delete(lines[key])
    db.flush()
    if cart is None:
        cart = Cart(user_id=user.user_id, restaurant_id=restaurant_id, version=1)
        _apply_constraints_to_cart(cart, order_constraints)
        db.add(cart)
    else:
        cart.restaurant_id = restaurant_id
        _apply_constraints_to_cart(cart, order_constraints)
        cart.version += 1
        cart.updated_at = func.now()
    db.flush()
    for key, qty in counts.items():
        if key in lines:
            lines[key].quantity = qty
        else:
            db.add(
                CartItem(cart_id=cart.id, dish_id=key, quantity=qty, restaurant_id=restaurant_id)
            )
    db.flush()
    return cart


def validate_shared_selection(
    db: Session, cart: Cart, shop: Restaurant, counts: dict[str, int], dishes: dict[str, Dish]
) -> CartSnapshot:
    """Project a full group basket using the host's live cart restrictions."""
    if any(not 1 <= qty <= MAX_QUANTITY for qty in counts.values()):
        raise AppError(code="INVALID_QUANTITY", message="Quantity is outside the integer range.")
    order = load_cart_order_constraints(cart)
    rules = current_constraints_for_user(
        db,
        cart.user_id,
        Restrictions(
            budget=order.budget, diet=order.diet, exclude_allergens=order.exclude_allergens
        ),
    )
    snapshot = _snapshot(db, cart, shop, counts, dishes, rules, order)
    validate_cart(snapshot)
    return snapshot


def import_shared_selection(
    db: Session,
    host: AuthenticatedUser,
    cart: Cart,
    shop: Restaurant,
    counts: dict[str, int],
    dishes: dict[str, Dish],
) -> CartSnapshot:
    """Replace the locked, verified host basket once. No checkout runs here."""
    snapshot = validate_shared_selection(db, cart, shop, counts, dishes)
    _persist(
        db,
        host,
        cart,
        load_cart_lines(db, cart),
        counts,
        shop.id,
        snapshot.order_constraints,
    )
    return snapshot.model_copy(update={"version": cart.version})


def clear_cart_after_checkout(
    db: Session,
    cart: Cart,
    lines: dict[str, CartItem],
    *,
    updated_at: datetime,
) -> None:
    """Clear cart items, unbind restaurant, clear temporary constraints, and bump version."""
    for line in lines.values():
        db.delete(line)
    db.flush()
    cart.restaurant_id = None
    _apply_constraints_to_cart(cart, OrderConstraints())
    cart.version += 1
    cart.updated_at = updated_at
    db.flush()


def add_to_cart(
    db: Session, user: AuthenticatedUser, input: CartMutationInput
) -> CartMutationResult:
    """Lock, project, validate and flush once logically. Caller must roll back on error."""
    cart = lock_cart(db, user)
    existing_constraints = load_cart_order_constraints(cart)
    lines = _lines(db, cart)
    before = {key: line.quantity for key, line in lines.items()}
    after = _project(before, input)
    removing = input.mode in {"clear", "remove"} or input.quantity == 0

    if input.mode == "clear" or (removing and not after):
        target_constraints = OrderConstraints()
    elif input.mode == "set_constraints":
        target_constraints = _merge_order_constraints(
            existing_constraints,
            budget=input.budget,
            diet=input.diet,
            exclude_allergens=input.exclude_allergens,
            max_eta_minutes=input.max_eta_minutes,
            preferences=input.preferences,
            replace=input.reset_order_constraints,
        )
    elif removing:
        # Preserve active order constraints while repairing an existing non-empty cart.
        target_constraints = existing_constraints
    else:
        target_constraints = _merge_order_constraints(
            existing_constraints,
            budget=input.budget,
            diet=input.diet,
            exclude_allergens=input.exclude_allergens,
            max_eta_minutes=input.max_eta_minutes,
            preferences=input.preferences,
            replace=input.reset_order_constraints,
        )

    rules = current_constraints(
        db,
        user,
        Restrictions(
            budget=target_constraints.budget,
            diet=target_constraints.diet,
            exclude_allergens=target_constraints.exclude_allergens,
        ),
    )

    ids = set(after)
    if input.dish_id:
        ids.add(input.dish_id)
    dishes = _catalogue(db, ids)
    current = restaurant_by_id(db, cart.restaurant_id) if cart and cart.restaurant_id else None
    shop = current if after else None
    if input.dish_id:
        dish = dishes[input.dish_id]
        if input.restaurant_id and input.restaurant_id != dish.restaurant_id:
            raise AppError(
                code="NOT_FOUND", status_code=404, message="Dish not found at that restaurant."
            )
        if not removing:
            shop = (
                current
                if current and current.id == dish.restaurant_id
                else restaurant_by_id(db, dish.restaurant_id)
            )
            if not shop.is_open:
                raise AppError(
                    status_code=409, code="CLOSED_RESTAURANT", message="The restaurant is closed."
                )
            if current and current.id != shop.id:
                raise AppError(
                    status_code=409,
                    code="CROSS_RESTAURANT_CART",
                    message="Ask before clearing the current cart to switch restaurants.",
                    details={"restaurant_id": current.id, "restaurant_name": current.name},
                )
    snapshot = _snapshot(db, cart, shop, after, dishes, rules, target_constraints)
    # Allow repair even when other lines are now incompatible.
    if not removing:
        validate_cart(snapshot)
    constraints_changed = target_constraints != existing_constraints
    if after == before and not constraints_changed:
        return CartMutationResult(changed=False, cart=snapshot)
    if cart is None and not after and not _has_any_order_constraint(target_constraints):
        return CartMutationResult(changed=False, cart=snapshot)
    cart = _persist(db, user, cart, lines, after, snapshot.restaurant_id, target_constraints)
    return CartMutationResult(
        changed=True, cart=snapshot.model_copy(update={"cart_id": cart.id, "version": cart.version})
    )
