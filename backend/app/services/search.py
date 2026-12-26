"""Read-only discovery. Restrict the SQL join first and price the matching rows per shop."""

from itertools import groupby

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, defer

from app.core.auth import AuthenticatedUser
from app.core.locations import CITY_FALLBACK_COORDINATES, CityCoordinate
from app.models import Dish, DishAllergen, Restaurant
from app.schemas.search import DishMatch, RestaurantMatch, SearchInput, SearchResult
from app.services.dietary_policy import DietaryPolicy
from app.services.eta import delivery_minutes, destination, eta_minutes, road_km
from app.services.pricing import ZERO, effective_budget, line_total

MATCH_LIMIT = 3


def _candidates(db: Session, filters: SearchInput, city: str, policy: DietaryPolicy):
    stmt = (
        select(Restaurant, Dish)
        .join(Dish, Dish.restaurant_id == Restaurant.id)
        .options(defer(Restaurant.description, raiseload=True))
        .where(Restaurant.city == city, *policy.predicates())
    )
    if filters.open_only:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if filters.cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == filters.cuisine.lower())
    if filters.query:
        stmt = stmt.where(
            or_(
                Restaurant.name.icontains(filters.query, autoescape=True),
                Dish.name.icontains(filters.query, autoescape=True),
            )
        )
    for column, low, high in (
        (Dish.price, filters.min_price, filters.max_price),
        (Dish.spice_level, filters.min_spice_level, filters.max_spice_level),
        (Dish.rating, filters.min_dish_rating, None),
        (Restaurant.rating, filters.min_rating, None),
    ):
        if low is not None:
            stmt = stmt.where(column >= low)
        if high is not None:
            stmt = stmt.where(column <= high)
    # Keep each restaurant contiguous. First eligible dish gives the shortest ETA.
    stmt = stmt.order_by(
        Restaurant.is_open.desc(),
        Restaurant.rating.desc(),
        Restaurant.id,
        Dish.prep_minutes,
        Dish.price,
        Dish.id,
    )
    return db.execute(stmt.execution_options(yield_per=100))


def search_restaurants(db: Session, user: AuthenticatedUser, filters: SearchInput) -> SearchResult:
    city = next(
        (c for c in CITY_FALLBACK_COORDINATES if c.lower() == (filters.city or user.city).lower()),
        None,
    )
    budget = effective_budget(user.default_budget, filters.budget)
    policy = DietaryPolicy.combine(
        user.diet,
        user.allergens,
        diet=filters.diet,
        veg_only=filters.veg_only,
        exclude=filters.exclude_allergens,
    )
    result = SearchResult(
        restaurants=[],
        city=city or filters.city or user.city,
        used_city_fallback=False,
        effective_budget=budget,
        quantity=filters.quantity,
        total=0,
        offset=filters.offset,
        limit=filters.limit,
        has_more=False,
        note=None,
    )
    if not city:
        result.note = "Unsupported city. Choose a supported delivery city."
        return result
    is_cross_city = city.lower() != (user.city or "").strip().lower()
    if is_cross_city:
        # Browsing another city must never compute ETA from unrelated profile coordinates.
        target, result.used_city_fallback = destination(city, None, None)
        result.note = (
            f"Browsing {city} (delivery is configured for {user.city}). "
            f"Estimated times use {city} city center and cannot be ordered until you update "
            "your delivery city in Preferences."
        )
    else:
        target, result.used_city_fallback = destination(city, user.profile.lat, user.profile.lng)
    page: dict[str, DishMatch] = {}
    rows = _candidates(db, filters, city, policy)
    for shop, group in groupby(rows, key=lambda row: row[0]):
        distance = road_km(CityCoordinate(float(shop.lat), float(shop.lng)), target)
        travel = delivery_minutes(distance)
        matches = []
        count = 0
        for _, dish in group:
            minutes = eta_minutes(dish.prep_minutes, travel, filters.quantity)
            if filters.max_eta_minutes is not None and minutes > filters.max_eta_minutes:
                continue
            total = line_total(dish.price, filters.quantity)
            if budget is not None and total > budget:
                continue
            count += 1
            if len(matches) < MATCH_LIMIT:
                matches.append(
                    DishMatch(
                        id=dish.id,
                        name=dish.name,
                        price=dish.price,
                        rating=dish.rating,
                        veg_type=dish.veg_type,
                        jain_friendly=dish.jain_friendly,
                        spice_level=dish.spice_level,
                        allergens=[],
                        prep_minutes=dish.prep_minutes,
                        eta_minutes=minutes,
                        estimated_total=total,
                    )
                )
        if not count:
            continue
        result.total += 1
        if filters.offset < result.total <= filters.offset + filters.limit:
            page.update({d.id: d for d in matches})
            result.restaurants.append(
                RestaurantMatch(
                    id=shop.id,
                    name=shop.name,
                    city=shop.city,
                    cuisine=shop.cuisine,
                    rating=shop.rating,
                    is_open=shop.is_open,
                    eta_minutes=matches[0].eta_minutes,
                    delivery_fee=ZERO,
                    matching_dish_count=count,
                    matching_dishes=matches,
                )
            )
    if page:
        tags = (
            select(DishAllergen)
            .where(DishAllergen.dish_id.in_(list(page)))
            .order_by(DishAllergen.allergen_code)
        )
        for tag in db.scalars(tags):
            page[tag.dish_id].allergens.append(tag.allergen_code)
    else:
        result.note = (
            "No compatible matches. Try another dish or cuisine."
            if not result.total
            else "Offset is past the last match. Reduce offset."
        )
    result.has_more = filters.offset + filters.limit < result.total
    return result
