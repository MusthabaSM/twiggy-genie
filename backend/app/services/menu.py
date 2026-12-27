"""Menu browsing and shared live catalogue checks for the cart."""

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.core.auth import AuthenticatedUser, AuthenticationError
from app.core.exceptions import AppError
from app.core.locations import CITY_FALLBACK_COORDINATES, CityCoordinate
from app.models import Dish, DishAllergen, Restaurant, UserAllergen, UserProfile
from app.schemas.menu import MenuInput, MenuItem, MenuRestaurant, MenuResult, Restrictions
from app.services.dietary_policy import DietaryPolicy
from app.services.eta import delivery_minutes, destination, eta_minutes, road_km
from app.services.pricing import effective_budget


@dataclass(frozen=True)
class Constraints:
    profile: UserProfile
    policy: DietaryPolicy
    budget: Decimal | None


def current_constraints(db: Session, user: AuthenticatedUser, options: Restrictions) -> Constraints:
    """Resolve persisted restrictions again after any wait for the cart lock."""
    return current_constraints_for_user(db, user.user_id, options)


def current_constraints_for_user(db: Session, user_id: UUID, options: Restrictions) -> Constraints:
    """Only call after the owning service verifies authority over this account."""
    profile = db.scalar(
        select(UserProfile)
        .where(UserProfile.user_id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update(read=True)
    )
    if profile is None:
        raise AuthenticationError()
    allergens = db.scalars(
        select(UserAllergen.allergen_code).where(UserAllergen.user_id == user_id)
    ).all()
    policy = DietaryPolicy.combine(
        profile.diet, allergens, diet=options.diet, exclude=options.exclude_allergens
    )
    return Constraints(profile, policy, effective_budget(profile.default_budget, options.budget))


def restaurant_by_id(db: Session, restaurant_id: str) -> Restaurant:
    shop = db.scalar(
        select(Restaurant)
        .options(defer(Restaurant.description, raiseload=True))
        .where(Restaurant.id == restaurant_id)
        .execution_options(populate_existing=True)
        .with_for_update(read=True)
    )
    if shop is None:
        raise AppError(status_code=404, code="NOT_FOUND", message="Restaurant not found.")
    return shop


def dish_tags(db: Session, ids: Collection[str]) -> dict[str, list[str]]:
    labels = defaultdict(list)
    if ids:
        for key, code in db.execute(
            select(DishAllergen.dish_id, DishAllergen.allergen_code)
            .where(DishAllergen.dish_id.in_(ids))
            .order_by(DishAllergen.allergen_code)
        ):
            labels[key].append(code)
    return labels


def dietary_issues(policy: DietaryPolicy, dish: Dish, tags: list[str]) -> list[str]:
    issues = []
    if not policy.accepts(dish, ()):
        issues.append("DIET_VIOLATION")
    if not policy.excluded.isdisjoint(tags):
        issues.append("ALLERGEN_VIOLATION")
    return issues


def delivery_info(shop: Restaurant, profile: UserProfile) -> tuple[list[str], int | None, bool]:
    issues = [] if shop.is_open else ["CLOSED_RESTAURANT"]
    if profile.city not in CITY_FALLBACK_COORDINATES or shop.city != profile.city:
        issues.append("CITY_MISMATCH")
    if issues:
        return issues, None, False
    try:
        target, fallback = destination(profile.city, profile.lat, profile.lng)
        distance = road_km(CityCoordinate(float(shop.lat), float(shop.lng)), target)
        return [], delivery_minutes(distance), fallback
    except ValueError:
        return ["INVALID_LOCATION"], None, False


def get_menu(db: Session, user: AuthenticatedUser, input: MenuInput) -> MenuResult:
    rules = current_constraints(db, user, input)
    shop = restaurant_by_id(db, input.restaurant_id)
    blocked, travel, fallback = delivery_info(shop, rules.profile)
    # Explicit filters narrow browsing. Profile conflicts stay visible and labelled.
    filters = DietaryPolicy.combine(
        input.diet or "nonveg", input.exclude_allergens, veg_only=input.veg_only
    )
    query = select(Dish).where(Dish.restaurant_id == shop.id, *filters.predicates())
    if input.query:
        query = query.where(Dish.name.icontains(input.query, autoescape=True))
    if input.max_price is not None:
        query = query.where(Dish.price <= input.max_price)
    dishes = db.scalars(query.order_by(Dish.id).execution_options(populate_existing=True)).all()
    tags = dish_tags(db, [dish.id for dish in dishes])
    items = []
    for dish in dishes:
        reasons = blocked + dietary_issues(rules.policy, dish, tags[dish.id])
        if rules.budget is not None and dish.price > rules.budget:
            reasons.append("BUDGET_EXCEEDED")
        if input.compatible_only and reasons:
            continue
        items.append(
            MenuItem(
                dish_id=dish.id,
                name=dish.name,
                price=dish.price,
                rating=dish.rating,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=tags[dish.id],
                prep_minutes=dish.prep_minutes,
                eta_minutes=eta_minutes(dish.prep_minutes, travel) if travel is not None else None,
                compatible_with_profile=not reasons,
                blocked_reasons=reasons,
            )
        )
    fastest = min(
        (i.eta_minutes for i in items if i.compatible_with_profile and i.eta_minutes is not None),
        default=None,
    )
    end = input.offset + input.limit
    return MenuResult(
        restaurant=MenuRestaurant(
            id=shop.id,
            name=shop.name,
            city=shop.city,
            cuisine=shop.cuisine,
            rating=shop.rating,
            is_open=shop.is_open,
            open_hours=shop.open_hours,
            eta_minutes=fastest,
            blocked_reasons=blocked,
        ),
        items=items[input.offset : end],
        total=len(items),
        limit=input.limit,
        offset=input.offset,
        has_more=end < len(items),
        effective_budget=rules.budget,
        uses_city_fallback=fallback,
    )
