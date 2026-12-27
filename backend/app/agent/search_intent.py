"""Conservative named-dish recognition and search-result presentation helpers."""

import re
from typing import Any

from app.schemas.search import SearchInput

_NUMBER = r"(?:[0-9]+|one|two|three|four|five|six|seven|eight|nine|ten)"
_LEAD = re.compile(
    r"^(?:(?:please\s+)?(?:find(?:\s+me)?|look\s+for|show(?:\s+me)?|order|get\s+me|add|"
    r"i\s+(?:want|would\s+like)|i['’]d\s+like|(?:can|could|may)\s+i\s+(?:get|have)|"
    r"(?:can|could)\s+you\s+(?:find|show|recommend)(?:\s+me)?)\s+)",
    re.I,
)
_COUNT = re.compile(rf"^{_NUMBER}\s+(?:(?:portions?|plates?|servings?|bowls?)\s+of\s+)?", re.I)
_QUALIFIER = re.compile(
    r"\s+(?:for|under|below|within|up\s+to|at\s+most|on\s+a\s+budget|without|excluding|"
    r"with\s+no|no|in|near\s+me|please|that\s+(?:arrives?|takes))\b|[,;.!?]",
    re.I,
)
_NAMED = re.compile(r"[\w]+(?:[ '’&()-]+[\w]+)*", re.UNICODE)
_GENERIC = re.compile(
    r"\b(?:anything|something|options?|choices?|recommendations?|food|meals?|"
    r"lunch|breakfast|dinner|snacks?|desserts?|restaurants?|caf[eé]s?|menu|"
    r"cuisines?|dishes?|items?|places?|nearby|spicy|vegetarian|veg|jain|"
    r"alternatives?|from|instead|swap|replace|remove|other|this|that|it|my|same|another|"
    r"cart|checkout|first|second|third|fourth|fifth|one|fastest|cheapest|best|"
    r"no|without|excluding|allerg(?:y|ic|ens?)|free)\b",
    re.I,
)
_ALTERNATIVES = re.compile(
    r"\b(?:or\s+(?:something|anything)\s+else|or\s+(?:other|similar)\s+"
    r"(?:dishes|options)|or\s+(?:an?\s+)?alternative|alternatives?\s+(?:are\s+)?"
    r"(?:okay|fine|welcome))\b",
    re.I,
)


def dish_words(value: str) -> str:
    """Normalize spacing and a trailing plural without erasing dish modifiers."""
    words = re.findall(r"[^\W_]+", value.casefold())
    if words and len(words[-1]) > 3 and words[-1].endswith("s"):
        words[-1] = words[-1][:-1]
    return " ".join(words)


def named_dish(message: str, *, cuisine: str | None = None) -> str | None:
    """Recognize a bounded positive dish request, leaving ambiguous requests to chat."""
    text = message.strip()
    if (
        accepts_alternatives(text)
        or _ALTERNATIVES.search(text)
        or re.search(r"\b(?:or|except|instead|rather\s+than|don['’]t|do\s+not)\b", text, re.I)
        or re.search(r"\b[dr]\d{3,4}\b", text, re.I)
        or re.search(r"\bfrom\b", text, re.I)
    ):
        return None
    lead = _LEAD.match(text)
    body = text[lead.end() :] if lead else text
    quoted = re.match(r"""["“]([^"”]{2,75})["”]""", body)
    if quoted:
        return quoted[1] if _NAMED.fullmatch(quoted[1]) else None
    if not lead and not re.search(rf"\b(?:for\s+{_NUMBER}|please)\b", body, re.I):
        return None
    body = re.sub(r"^to\s+(?:order|get|have|try)\s+", "", body, flags=re.I)
    body = _COUNT.sub("", body)
    body = re.sub(r"^(?:a|an|some|the)\s+", "", body, flags=re.I)
    body = re.sub(r"^(?:jain|veg|vegetarian|nonveg|spicy|mild)\s+", "", body, flags=re.I)
    qualifier = _QUALIFIER.search(body)
    candidate = body[: qualifier.start()].strip() if qualifier else body.strip()
    if (
        not 2 <= len(candidate) <= 75
        or not _NAMED.fullmatch(candidate)
        or not 1 <= len(candidate.split()) <= 6
        or _GENERIC.search(candidate)
        or cuisine
        and dish_words(candidate) == dish_words(cuisine)
    ):
        return None
    return candidate


def matches_dish(target: str, name: str) -> bool:
    name, target = dish_words(name), dish_words(target)
    return bool(target) and f" {target} " in f" {name} "


def restrict_result(result: dict[str, Any], target: str) -> dict[str, Any]:
    """Search can match a restaurant name. Only propagate matching dishes here."""
    restaurants = []
    for shop in result.get("restaurants", []):
        dishes = shop.get("matching_dishes", [])
        matching = [dish for dish in dishes if matches_dish(target, dish.get("name", ""))]
        if not matching:
            continue
        if len(matching) == len(dishes):
            restaurants.append(shop)
        else:
            restaurants.append(
                {
                    **shop,
                    "matching_dishes": matching,
                    "matching_dish_count": len(matching),
                    "eta_minutes": min(dish["eta_minutes"] for dish in matching),
                }
            )
    if len(restaurants) == len(result.get("restaurants", [])):
        return {**result, "restaurants": restaurants}
    return {**result, "restaurants": restaurants, "total": len(restaurants)}


def accepts_alternatives(message: str) -> bool:
    text = message.casefold().strip(" .!?")
    return bool(
        re.fullmatch(
            r"(?:yes|sure|okay|ok|go ahead)(?:,?\s+please)?"
            r"|(?:(?:yes|sure|okay),?\s+)?(?:show me|find|look for|what are) "
            r"(?:(?:some|other|the|my) )?alternatives(?:,?\s+please)?",
            text,
        )
    )


def search_scope(args: dict[str, Any]) -> dict[str, Any]:
    """Normalize non-query filters without carrying pagination."""
    scope = SearchInput.model_validate(args).model_dump(exclude={"query", "limit", "offset"})
    scope["exclude_allergens"] = sorted(scope["exclude_allergens"])
    return scope


def narrows_query(previous: str | None, current: str | None) -> bool:
    if not current or current == previous:
        return False
    return not previous or matches_dish(previous, current)
