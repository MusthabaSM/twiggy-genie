import pytest

from app.models import Dish
from app.services.dietary_policy import DietaryPolicy


@pytest.mark.parametrize(
    "diet,expected",
    [
        ("veg", [True, True, False, False]),
        ("jain", [True, False, False, False]),
        ("eggetarian", [True, True, True, False]),
        ("nonveg", [True, True, True, True]),
    ],
)
def test_intersection(diet, expected):
    policy = DietaryPolicy.combine(diet, [], diet="nonveg")
    meals = [
        Dish(veg_type=t, jain_friendly=j)
        for t, j in [("veg", True), ("veg", False), ("egg", False), ("nonveg", False)]
    ]
    assert [policy.accepts(meal, []) for meal in meals] == expected
    assert not DietaryPolicy.combine("nonveg", [], diet="jain").accepts(
        Dish(veg_type="egg", jain_friendly=True), []
    )
    assert not DietaryPolicy.combine(diet, [], veg_only=True).accepts(meals[2], [])


@pytest.mark.parametrize(
    "tag", ["peanut", "tree_nut", "dairy", "gluten", "soy", "shellfish", "egg"]
)
def test_exclusions(tag):
    policy = DietaryPolicy.combine("nonveg", [tag.upper()], exclude=["dairy", "egg"])
    dish = Dish(veg_type="veg", jain_friendly=True)
    assert policy.accepts(dish, [])
    for excluded in [tag, "dairy", "egg"]:
        assert not policy.accepts(dish, [excluded])
