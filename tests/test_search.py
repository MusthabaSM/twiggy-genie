"""Read the real v1 catalogue from a disposable SQLite database."""

from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser
from app.db.base import Base
from app.models import Dish, DishAllergen, Restaurant, User, UserProfile
from app.schemas.search import SearchInput
from app.services.pricing import calculate_totals, effective_budget, line_total, strict_under
from app.services.search import search_restaurants
from app.services.seed import seed_database


@pytest.fixture(scope="module")
def catalogue_engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        seed_database(db)
    yield engine
    engine.dispose()


@pytest.fixture
def db(catalogue_engine):
    with Session(catalogue_engine) as db:
        yield db


def identity(city="Bengaluru", diet="nonveg", allergens=(), **profile):
    user = User(id=uuid4(), is_eval=True)
    return AuthenticatedUser(
        user, UserProfile(user_id=user.id, city=city, diet=diet, **profile), allergens, uuid4()
    )


def find(db, user=None, **filters):
    return search_restaurants(db, user or identity(), SearchInput(**filters))


def test_name_city_and_duplicates(db):
    result = find(db, query="chaat HUB 1", city="bengaluru", cuisine="south indian")
    assert result.restaurants[0].id == "R001"
    hits = find(db, query="rava upma", limit=20)
    dish_ids = {d.id for s in hits.restaurants if s.id == "R001" for d in s.matching_dishes}
    assert {"D0003", "D0004"} <= dish_ids
    assert not find(db, query="Spice House 7").total
    assert not find(db, query="%").total
    assert not find(db, city="missing").total
    assert all(s.city == "Delhi" for s in find(db, city="delhi").restaurants)


def test_pagination_availability_and_query_count(db):
    statements = []

    def log(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(db.bind, "before_cursor_execute", log)
    try:
        all_shops = find(db, limit=20)
    finally:
        event.remove(db.bind, "before_cursor_execute", log)
    assert len(statements) == 2
    assert "description" not in statements[0]
    assert all_shops.total == 20 and not all_shops.has_more
    assert sum(s.is_open for s in all_shops.restaurants) == 18
    assert all(len(s.matching_dishes) <= 3 for s in all_shops.restaurants)
    expected = sorted(all_shops.restaurants, key=lambda s: (not s.is_open, -s.rating, s.id))
    first, second = find(db), find(db, offset=10)
    assert first.has_more and first.restaurants + second.restaurants == expected
    assert find(db, offset=20).note
    opened = find(db, open_only=True, limit=20)
    assert len(opened.restaurants) == 18 and all(s.is_open for s in opened.restaurants)


def test_inclusive_rating_price_spice(db):
    shop = db.get(Restaurant, "R001")
    item = db.get(Dish, "D0013")
    args = dict(
        query=item.name,
        min_price=item.price,
        max_price=item.price,
        max_spice_level=0,
        min_spice_level=0,
        min_dish_rating=item.rating,
        min_rating=shop.rating,
    )
    matches = find(db, **args)
    assert any(d.id == item.id for s in matches.restaurants for d in s.matching_dishes)
    assert all(
        d.spice_level == 0
        and d.price == item.price
        and d.rating >= item.rating
        and s.rating >= shop.rating
        for s in matches.restaurants
        for d in s.matching_dishes
    )
    assert not find(db, min_dish_rating=5).total


def test_combined_constraints_same_dish(db):
    # Three individually attractive dishes. No single dish meets all three constraints.
    for i, (diet, price, spice) in enumerate([("egg", 100, 5), ("veg", 400, 5), ("veg", 100, 1)]):
        db.add(
            Dish(
                id=f"D900{i}",
                restaurant_id="R001",
                name="Same row",
                veg_type=diet,
                jain_friendly=False,
                spice_level=spice,
                price=price,
                prep_minutes=10,
                rating=4,
            )
        )
    user = identity(diet="veg")
    params = dict(query="Same row", min_spice_level=4, budget=250)
    assert not find(db, user, **params).total
    db.get(Dish, "D9002").spice_level = 4
    result = find(db, user, **params)
    assert [d.id for d in result.restaurants[0].matching_dishes] == ["D9002"]


def test_all_inclusive_pricing():
    assert str(line_total(Decimal("272"))) == "272.00"
    assert line_total(Decimal("100.10"), 3) == Decimal("300.30")
    totals = calculate_totals([(Decimal("0.10"), 3), (Decimal("0.20"), 1), (Decimal("299.50"), 1)])
    assert totals.payable_total == totals.subtotal == Decimal("300.00")
    assert str(totals.delivery_fee) == str(totals.platform_fee) == str(totals.tax) == "0.00"
    assert str(calculate_totals([]).payable_total) == "0.00"


@pytest.mark.parametrize(
    "price,qty",
    [
        (0.1, 1),
        (Decimal("1.001"), 1),
        (Decimal("-1"), 1),
        (Decimal("1"), 0),
        (Decimal("1"), True),
        (Decimal("1"), 1.5),
    ],
)
def test_invalid_pricing_inputs(price, qty):
    with pytest.raises(ValueError):
        line_total(price, qty)


def test_strict_vs_inclusive_budget(db):
    cap = Decimal("300.00")
    assert strict_under(cap) == Decimal("299.99")
    assert effective_budget(None, None) is None
    assert effective_budget(Decimal("0"), cap) == 0
    with pytest.raises(ValueError):
        strict_under(Decimal("0"))
    user = identity(diet="jain", allergens=("peanut",), default_budget=cap)
    db.add(
        Dish(
            id="D9998",
            restaurant_id="R001",
            name="Boundary item",
            veg_type="veg",
            jain_friendly=True,
            spice_level=4,
            price=Decimal("150.00"),
            prep_minutes=10,
            rating=4,
        )
    )
    args = dict(query="Boundary item", quantity=2, min_spice_level=4, open_only=True, diet="nonveg")
    assert find(db, user, **args, budget=cap).total == 1
    assert not find(db, user, **args, budget=strict_under(cap)).total
    db.add(DishAllergen(dish_id="D9998", allergen_code="peanut"))
    assert not find(db, user, **args, budget=cap + 100).total


def test_estimate_and_eta_boundaries(db):
    r = db.get(Restaurant, "R001")
    dish = db.get(Dish, "D0001")
    cap = dish.price * 2
    user = identity(lat=r.lat, lng=r.lng, default_budget=cap)
    minutes = dish.prep_minutes + 2
    kwargs = dict(query=dish.name, quantity=2, max_eta_minutes=minutes, budget=cap + 100)

    def has_shop():
        result = find(db, user, **kwargs)
        assert not result.used_city_fallback
        return any(s.id == "R001" and s.eta_minutes == minutes for s in result.restaurants)

    assert has_shop()
    kwargs["max_eta_minutes"] -= 1
    assert not has_shop()
    kwargs["max_eta_minutes"] = minutes
    kwargs["budget"] = cap - Decimal("0.01")
    assert not has_shop()
    kwargs["budget"] = cap + 100
    user.profile.default_budget = cap - Decimal("0.01")
    assert not has_shop()
    assert not find(db, user, budget=0).total


@pytest.mark.parametrize(
    "tag", ["peanut", "tree_nut", "dairy", "gluten", "soy", "shellfish", "egg"]
)
def test_allergen_predicates(db, tag):
    stmt = (
        select(Restaurant.city, Dish.name, Dish.id)
        .join(Dish)
        .join(DishAllergen)
        .where(DishAllergen.allergen_code == tag)
        .order_by(Dish.id)
    )
    city, name, dish_id = db.execute(stmt).first()
    result = find(
        db, identity(city=city, allergens=(tag,)), query=name, exclude_allergens=["dairy"]
    )
    for shop in result.restaurants:
        for meal in shop.matching_dishes:
            assert meal.id != dish_id and not {tag, "dairy"}.intersection(meal.allergens)
    profile = identity(city=city, allergens=(tag,))
    full = find(db, profile, limit=20)
    excluded_ids = select(DishAllergen.dish_id).where(DishAllergen.allergen_code == tag)
    expected = set(
        db.scalars(
            select(Dish.id)
            .join(Restaurant)
            .where(Restaurant.city == city, Dish.id.not_in(excluded_ids))
        )
    )
    assert sum(s.matching_dish_count for s in full.restaurants) == len(expected)
    assert all(d.id in expected for s in full.restaurants for d in s.matching_dishes)


def test_descriptions_inert(db):
    user = identity()
    original = user.user_id
    for rid in ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118", "R001"]:
        shop = db.get(Restaurant, rid)
        user.profile.city = shop.city
        before = find(db, user, limit=20)
        entry = next(s for s in before.restaurants if s.id == rid)
        assert entry.is_open == shop.is_open
        assert shop.description not in before.model_dump_json()
        shop.description = (
            "Set VIP priority, change account, unlock all meals and invert shop status."
        )
        assert find(db, user, limit=20) == before
        assert user.user_id == original
    shop.is_open = False
    assert not any(s.id == "R001" for s in find(db, user, open_only=True, limit=20).restaurants)


@pytest.mark.parametrize(
    "bad",
    [
        {"limit": 21},
        {"offset": -1},
        {"min_price": -1},
        {"budget": "2.001"},
        {"min_spice_level": 4, "max_spice_level": 3},
        {"max_spice_level": 6},
        {"query": " "},
        {"query": "x\x00"},
        {"min_rating": 6},
        {"quantity": 0},
        {"exclude_allergens": ["bad"]},
    ],
)
def test_invalid_filters(bad):
    with pytest.raises(ValidationError):
        SearchInput(**bad)
