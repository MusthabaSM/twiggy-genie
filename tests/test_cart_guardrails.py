"""Service-level policy and atomicity tests independent of MCP."""

from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from test_menu_cart import catalogue as catalogue
from test_menu_cart import db as db
from test_menu_cart import edit, identity

from app.core.exceptions import AppError
from app.models import Cart, Dish, DishAllergen, Restaurant, UserAllergen
from app.schemas.cart import CartMutationInput
from app.schemas.menu import MenuInput
from app.services.cart import view_cart
from app.services.menu import get_menu


def rejected(db, user, code, key, **kwargs):
    before = view_cart(db, user)
    with pytest.raises(AppError) as exc:
        edit(db, user, key, **kwargs)
    assert exc.value.code == code
    db.expire_all()
    assert view_cart(db, user) == before
    return exc.value.details


@pytest.mark.parametrize("quantity", [-1, True, 1.5, "2", None, 2**31])
def test_invalid_quantity(quantity):
    with pytest.raises(ValidationError):
        CartMutationInput(dish_id="D0001", quantity=quantity)


@pytest.mark.parametrize(
    "args",
    [
        {},
        dict(mode="clear", dish_id="D0001"),
        dict(mode="set", dish_id="D0001"),
        dict(mode="remove", dish_id="D0001", quantity=1),
        dict(mode="replace", dish_id="D0001"),
        dict(mode="replace", dish_id="D0001", replace_dish_id="D0001"),
        dict(mode="replace", dish_id="D0001", replace_dish_id="D0003", quantity=0),
        dict(mode="increment", dish_id="D0001", replace_dish_id="D0003"),
        dict(dish_id="D0001", user_id="other"),
        dict(mode="switch"),
    ],
)
def test_invalid_operations(args):
    with pytest.raises(ValidationError):
        CartMutationInput(**args)


def test_restaurant_ownership_and_location(db):
    user = identity(db)
    rejected(db, user, "NOT_FOUND", "D9999")
    rejected(db, user, "NOT_FOUND", "D0001", restaurant_id="R002")
    rejected(db, user, "CITY_MISMATCH", "D0027")
    assert db.scalar(select(Cart)) is None
    saved = edit(db, user, "D0001").cart
    details = rejected(db, user, "CROSS_RESTAURANT_CART", "D0151")
    assert details == dict(restaurant_id="R001", restaurant_name=saved.restaurant_name)
    rejected(db, user, "CROSS_RESTAURANT_CART", "D0151", mode="replace", replace_dish_id="D0001")
    rejected(db, user, "NOT_FOUND", "D0005", mode="replace", replace_dish_id="D0003")


def test_all_closed_shops_browse_only(db):
    closed = db.scalars(select(Restaurant).where(~Restaurant.is_open)).all()
    assert len(closed) == 9
    for shop in closed:
        user = identity(db, city=shop.city, diet="nonveg")
        menu = get_menu(db, user, MenuInput(restaurant_id=shop.id))
        assert not menu.restaurant.is_open and menu.restaurant.eta_minutes is None
        assert len(menu.items) == 25 and all(
            not i.compatible_with_profile
            and "CLOSED_RESTAURANT" in i.blocked_reasons
            and i.eta_minutes is None
            for i in menu.items
        )
        rejected(db, user, "CLOSED_RESTAURANT", menu.items[0].dish_id)


@pytest.mark.parametrize(
    ("diet", "city", "key"),
    [
        ("veg", "Bengaluru", "D0002"),
        ("veg", "Delhi", "D0056"),
        ("jain", "Bengaluru", "D0001"),
        ("eggetarian", "Bengaluru", "D0002"),
    ],
)
def test_diets_cannot_be_relaxed(db, diet, city, key):
    user = identity(db, diet, city)
    rejected(db, user, "DIET_VIOLATION", key, diet="nonveg")


def test_egg_diet_and_egg_allergy_are_independent(db):
    user = identity(db, "eggetarian", "Delhi")
    assert edit(db, user, "D0056").cart.items[0].veg_type == "egg"
    user = identity(db, "nonveg", "Pune", ["egg"])
    assert db.get(Dish, "D0114").veg_type == "nonveg"
    rejected(db, user, "ALLERGEN_VIOLATION", "D0114")
    assert edit(db, identity(db, "jain"), "D0005").cart.items[0].jain_friendly


@pytest.mark.parametrize(
    "code", ["egg", "dairy", "tree_nut", "gluten", "peanut", "shellfish", "soy"]
)
def test_every_exclusion(db, code):
    key, city = db.execute(
        select(Dish.id, Restaurant.city)
        .select_from(Dish)
        .join(Restaurant)
        .join(DishAllergen)
        .where(Restaurant.is_open, DishAllergen.allergen_code == code)
        .order_by(Dish.id)
    ).first()
    user = identity(db, "nonveg", city, [code])
    rejected(db, user, "ALLERGEN_VIOLATION", key)


def test_additional_constraints_and_failed_replacement(db):
    user = identity(db, allergens=["peanut", "tree_nut"])
    edit(db, user, "D0001", quantity=2)
    swap = dict(mode="replace", replace_dish_id="D0001")
    rejected(db, user, "ALLERGEN_VIOLATION", "D0003", **swap)
    rejected(db, user, "ALLERGEN_VIOLATION", "D0010", **swap)
    rejected(db, user, "DIET_VIOLATION", "D0002", **swap)
    rejected(db, user, "DIET_VIOLATION", "D0005", diet="jain")
    rejected(db, user, "BUDGET_EXCEEDED", "D0005", budget=571, **swap)
    rejected(db, user, "NOT_FOUND", "D9999", **swap)
    rejected(db, identity(db), "ALLERGEN_VIOLATION", "D0004", exclude_allergens=["gluten"])


def test_inclusive_budget_and_exact_overage(db):
    user = identity(db, budget=Decimal("686.00"))
    edit(db, user, "D0001")
    details = rejected(db, user, "BUDGET_EXCEEDED", "D0001", budget="685.99")
    assert details["projected_total"] == "686.00" and details["over_by"] == "0.01"
    assert edit(db, user, "D0001", budget=686).cart.remaining_budget == 0
    rejected(db, user, "BUDGET_EXCEEDED", "D0001", budget=2000)
    rejected(db, user, "BUDGET_EXCEEDED", "D0005")
    rejected(db, identity(db), "BUDGET_EXCEEDED", "D0001", budget=0)


def test_stale_lines_checked_on_view_and_mutation_but_removable(db):
    user = identity(db, diet="nonveg")
    edit(db, user, "D0002")
    edit(db, user, "D0003")
    user.profile.diet = "veg"
    user.profile.default_budget = Decimal("10")
    db.add(UserAllergen(user_id=user.user_id, allergen_code="gluten"))
    db.flush()
    changed = view_cart(db, user)
    assert set(changed.constraint_issues) == {
        "DIET_VIOLATION",
        "ALLERGEN_VIOLATION",
        "BUDGET_EXCEEDED",
    }
    assert not changed.compatible_with_profile
    rejected(db, user, "DIET_VIOLATION", "D0005")
    db.get(Restaurant, "R001").is_open = False
    db.flush()
    repaired = edit(db, user, "D0002", quantity=0).cart
    assert repaired.version == 3 and repaired.eta_minutes is None
    assert "CLOSED_RESTAURANT" in repaired.constraint_issues
    assert edit(db, user, mode="clear").cart.is_empty


def test_live_price_and_count_overflow(db):
    user = identity(db)
    edit(db, user, "D0001")
    db.get(Dish, "D0001").price = Decimal("342.99")
    db.flush()
    assert view_cart(db, user).total == Decimal("342.99")
    rejected(db, user, "INVALID_QUANTITY", "D0001", quantity=2**31 - 1)
    db.get(Dish, "D0001").price = Decimal("500.00")
    db.flush()
    rejected(db, user, "INVALID_QUANTITY", "D0001", mode="set", quantity=2**31 - 1)
