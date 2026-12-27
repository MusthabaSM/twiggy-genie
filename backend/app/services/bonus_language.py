"""Bounded English, Hinglish and Tanglish syntax for read-only discovery."""

import re
from decimal import Decimal

from app.schemas.search import SearchInput

_DISH = (
    r"(?:(?P<quantity>[1-9][0-9]?)\s+)?"
    r"(?:(?P<diet>veg|vegetarian|jain|eggetarian)\s+)?"
    r"(?P<dish>[a-z][a-z -]{0,49}?)"
)
_INR = r"₹?\s*[0-9]{1,7}(?:\.[0-9]{1,2})?"
_ALLERGEN_LIST = r"(?P<allergens>[a-z][a-z ,]*?)"
_END = r"(?:\s+please)?[.!]?"
_PHRASES = (
    re.compile(
        rf"find\s+{_DISH}(?:\s+(?:under\s+(?P<strict>{_INR})|"
        rf"up to\s+(?P<inclusive>{_INR})))?(?:\s+without\s+{_ALLERGEN_LIST})?{_END}"
    ),
    re.compile(
        rf"{_DISH}\s+dikhao(?:,\s*(?:(?P<strict>{_INR})\s+se kam|"
        rf"(?P<inclusive>{_INR})\s+tak))?(?:,\s*{_ALLERGEN_LIST}\s+ke bina)?{_END}"
    ),
    re.compile(
        rf"{_DISH}\s+kaattu(?:,\s*(?:(?P<strict>{_INR})\s+kulla|"
        rf"(?P<inclusive>{_INR})\s+varai))?(?:,\s*{_ALLERGEN_LIST}\s+illama)?{_END}"
    ),
)
_DISHES = frozenset(
    {
        "dosa",
        "idli",
        "upma",
        "poha",
        "biryani",
        "pulao",
        "thali",
        "paneer",
        "dal",
        "samosa",
        "chaat",
        "pakora",
        "sandwich",
        "wrap",
        "soup",
        "fried rice",
        "noodles",
    }
)
_ALLERGENS = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "dairy": "dairy",
    "gluten": "gluten",
    "soy": "soy",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
}
_DIETS = {"veg": "veg", "vegetarian": "veg", "jain": "jain", "eggetarian": "eggetarian"}


def discovery_query(text: str) -> SearchInput | None:
    """Map the complete supported phrase to a validated search or reject it."""
    cleaned = " ".join(text.casefold().split())
    match = next((result for pattern in _PHRASES if (result := pattern.fullmatch(cleaned))), None)
    if not match or match["dish"] not in _DISHES:
        return None
    quantity = int(match["quantity"] or 1)
    if quantity > 50:
        return None
    amount = match["strict"] or match["inclusive"]
    budget = Decimal(amount.replace("₹", "").strip()) if amount else None
    if match["strict"]:
        if budget is None or budget < Decimal("0.01"):
            return None
        budget -= Decimal("0.01")
    excluded = set()
    if match["allergens"]:
        for name in match["allergens"].removesuffix(" please").split(","):
            code = _ALLERGENS.get(name.strip())
            if code is None:
                return None
            excluded.add(code)
    return SearchInput(
        query=match["dish"],
        diet=_DIETS.get(match["diet"]),
        quantity=quantity,
        budget=budget,
        exclude_allergens=sorted(excluded),
        open_only=True,
        limit=4,
    )
