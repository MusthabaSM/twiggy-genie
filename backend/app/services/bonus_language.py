"""Parse bounded, read-only English, Hinglish and Tanglish catalogue searches."""

import re
from decimal import Decimal

from app.schemas.search import SearchInput

_DISHES = (
    "fried rice",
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
    "noodles",
)
_PORTIONS = {"one": 1, "two": 2, "ek": 1, "do": 2, "oru": 1, "rendu": 2, "irandu": 2}
_DIETS = {"veg": "veg", "vegetarian": "veg", "jain": "jain", "eggetarian": "eggetarian"}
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
_SEARCH = re.compile(
    r"(?:(?P<lead>find|show me)\s+)?"
    rf"(?:(?P<quantity>[1-9][0-9]?|{'|'.join(_PORTIONS)})\s+)?"
    rf"(?:(?P<diet>{'|'.join(_DIETS)})\s+)?"
    rf"(?P<dish>{'|'.join(_DISHES)})"
    r"(?:\s+(?P<trail>dikhao|kaattu))?(?=$|[\s,])"
)
_AMOUNT = r"(?:₹|rs\.?\s*|inr\s*)?\s*(?P<amount>[0-9]{1,7}(?:\.[0-9]{1,2})?)"
_MINUTES = r"(?P<minutes>[1-9][0-9]{0,3})\s*(?:minutes?|mins?)"
_BUDGET = (
    re.compile(rf"(?P<limit>under|up to)\s+{_AMOUNT}\b"),
    re.compile(rf"{_AMOUNT}\s+(?P<limit>se kam|tak|kulla|varai)\b"),
)
_ETA = (
    re.compile(rf"within\s+{_MINUTES}\b"),
    re.compile(rf"{_MINUTES}\s+(?:ke andar|kulla|varai)\b"),
)
_TAG = r"(?:" + "|".join(sorted(_ALLERGENS, key=len, reverse=True)) + r")\b"
_TAG_SEPARATOR = r"(?:\s*,\s*|\s+(?:and|aur|um)\s+)"
_TAG_LIST = rf"(?P<tags>{_TAG}(?:{_TAG_SEPARATOR}{_TAG})*)"
_EXCLUSION = (
    re.compile(rf"(?:without|no)\s+{_TAG_LIST}"),
    re.compile(rf"{_TAG_LIST}\s+(?:ke bina|illama|vendam|venam)\b"),
)
_SPICE = (
    ("not too spicy", None, 2),
    ("zyada teekha nahi", None, 2),
    ("romba kaaram vendam", None, 2),
    ("romba kaaram venam", None, 2),
    ("no spice", None, 0),
    ("kaaram vendam", None, 0),
    ("kaaram venam", None, 0),
    ("not spicy", None, 2),
    ("non-spicy", None, 2),
    ("mild", None, 2),
    ("spicy", 4, None),
    ("teekha", 4, None),
    ("kaaram", 4, None),
)
_SPICE_WORDS = re.compile(
    r"(?P<spice>" + "|".join(re.escape(text) for text, _, _ in _SPICE) + r")\b"
)
_SPICE_BOUNDS = {text: (minimum, maximum) for text, minimum, maximum in _SPICE}
_QUALIFIERS = {
    "budget": _BUDGET,
    "eta": _ETA,
    "allergens": _EXCLUSION,
    "spice": (_SPICE_WORDS,),
}
_SEPARATOR = re.compile(r"(?:\s*,\s*|\s+)")


def _qualifiers(text: str) -> dict[str, re.Match[str]] | None:
    parsed: dict[str, re.Match[str]] = {}
    while text:
        separator = _SEPARATOR.match(text)
        if not separator:
            return None
        text = text[separator.end() :]
        if text == "please":
            break
        found = next(
            (
                (field, match)
                for field, patterns in _QUALIFIERS.items()
                for pattern in patterns
                if (match := pattern.match(text))
            ),
            None,
        )
        if found is None or found[0] in parsed:
            return None
        field, match = found
        parsed[field] = match
        text = text[match.end() :]
    return parsed


def discovery_query(text: str) -> SearchInput | None:
    """Consume every qualifier or decline the search. Never rewrite a chat instruction."""
    cleaned = " ".join(text.casefold().split()).removesuffix(".").removesuffix("!")
    head = _SEARCH.match(cleaned)
    if not head or not (head["lead"] or head["trail"]):
        return None
    clauses = _qualifiers(cleaned[head.end() :])
    if clauses is None:
        return None
    count = head["quantity"] or "1"
    quantity = _PORTIONS[count] if count in _PORTIONS else int(count)
    if quantity > 50:
        return None

    budget_clause = clauses.get("budget")
    budget = Decimal(budget_clause["amount"]) if budget_clause else None
    if budget_clause and budget_clause["limit"] in {"under", "se kam", "kulla"}:
        if budget < Decimal("0.01"):
            return None
        budget -= Decimal("0.01")

    eta_clause = clauses.get("eta")
    eta = int(eta_clause["minutes"]) if eta_clause else None
    if eta is not None and eta > 1440:
        return None
    allergen_clause = clauses.get("allergens")
    excluded = (
        sorted({_ALLERGENS[tag] for tag in re.split(_TAG_SEPARATOR, allergen_clause["tags"])})
        if allergen_clause
        else []
    )
    spice_clause = clauses.get("spice")
    minimum, maximum = _SPICE_BOUNDS[spice_clause["spice"]] if spice_clause else (None, None)
    return SearchInput(
        query=head["dish"],
        diet=_DIETS.get(head["diet"]),
        quantity=quantity,
        budget=budget,
        exclude_allergens=excluded,
        max_eta_minutes=eta,
        min_spice_level=minimum,
        max_spice_level=maximum,
        open_only=True,
        limit=4,
    )
