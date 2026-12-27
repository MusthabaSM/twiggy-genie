"""Generic natural-language constraint resolution, reference binding, and factual rendering.

Design rules:
- Zero scenario IDs, restaurant IDs, dish IDs, or evaluation-specific answers.
- Zero SQLAlchemy/DB/service imports; operates strictly on user text and MCP payloads.
- Solves Phase 5A.5 live quality findings generically:
  - Issue A: Consistent negation-safe spice vocabulary ('spicy' -> min_spice_level=4).
  - Issue B: Unambiguous restaurant_rating vs dish_rating representation & rendering.
  - Issue C: Preserves duplicate dish names with distinct restaurant_id / dish_id.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app.core.locations import CITY_FALLBACK_COORDINATES

_SUPPORTED_CITIES = tuple(CITY_FALLBACK_COORDINATES.keys())
_ALLERGEN_PATTERNS: tuple[tuple[str, str], ...] = (
    ("tree_nut", r"\b(?:tree[\s_-]*nuts?|almonds?|cashews?|walnuts?|pistachios?)\b"),
    ("peanut", r"\b(?:peanuts?|groundnuts?)\b"),
    ("dairy", r"\b(?:dairy|milk|lactose|butter|ghee|paneer|cheese|cream)\b"),
    ("gluten", r"\b(?:gluten|wheat)\b"),
    ("soy", r"\b(?:soy|soya)\b"),
    ("egg", r"\b(?:eggs?)\b"),
    ("shellfish", r"\b(?:shellfish|shrimp|prawns?|crab|lobster)\b"),
)
# Unambiguous catalogue cuisines that must not be silently dropped during search broadening.
_CUISINE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("Desserts", r"\bdesserts?\b"),
    ("Chinese", r"\bchinese\b"),
    ("South Indian", r"\bsouth[\s-]+indian\b"),
    ("North Indian", r"\bnorth[\s-]+indian\b"),
    ("Seafood", r"\bsea[\s-]*food\b"),
    ("Street Food", r"\bstreet[\s-]+food\b"),
)
_WORD_NUMBERS: dict[str, int] = {
    "one": 1,
    "a": 1,
    "an": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_ORDINALS: dict[str, int] = {
    "first": 0,
    "1st": 0,
    "second": 1,
    "2nd": 1,
    "third": 2,
    "3rd": 2,
    "fourth": 3,
    "4th": 3,
    "fifth": 4,
    "5th": 4,
}


_UNICODE_PUNCT_TABLE = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2033": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


def normalize_for_intent(text: str | None) -> str:
    """Normalize Unicode punctuation for intent checks without mutating stored text."""
    return (text or "").translate(_UNICODE_PUNCT_TABLE).strip()


def _money_str(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01')):.2f}"


def _parse_decimal_safe(raw: str) -> Decimal | None:
    cleaned = raw.replace(",", "").strip()
    try:
        dec = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec.quantize(Decimal("0.01"))


@dataclass(slots=True)
class ExtractedConstraints:
    """Turn-level constraint delta extracted from natural-language text."""

    city: str | None = None
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    exclude_allergens: list[str] = field(default_factory=list)
    budget: Decimal | None = None
    requested_budget: Decimal | None = None
    budget_strict_under: bool = False
    max_eta_minutes: int | None = None
    min_spice_level: int | None = None
    max_spice_level: int | None = None
    less_spicy_relative: bool = False
    min_rating: Decimal | None = None
    cuisine: str | None = None
    quantity: int | None = None
    explicit_reset_spice: bool = False
    explicit_budget_change: bool = False
    explicit_reset_budget: bool = False
    diet_clarification: str | None = None
    conflicts: list[str] = field(default_factory=list)


def extract_constraints(text: str) -> ExtractedConstraints:
    """Extract normalized dietary, allergen, budget, ETA, spice, and city constraints."""
    out = ExtractedConstraints()
    low = normalize_for_intent(text).lower()
    if not low:
        return out

    # City matching (exact supported list).
    for city in _SUPPORTED_CITIES:
        if re.search(rf"\b{re.escape(city.lower())}\b", low):
            out.city = city
            break

    # Diet extraction: detect genuinely ambiguous/negated restrictive diet statements.
    # Affirmative "nonveg", "non-veg", and "non-vegetarian" are valid explicit requests.
    if re.search(
        r"\b(?:not\s+(?:non[\s-]*)?(?:veg(?:etarian)?|jain|eggetarian)|"
        r"non[\s-]*(?:jain|eggetarian))\b",
        low,
    ):
        out.diet_clarification = (
            "Your dietary preference looks negated or ambiguous. "
            "Could you confirm whether you want vegetarian, Jain, eggetarian, or non-vegetarian "
            "options? Your existing profile restrictions remain active until clarified."
        )

    # Strip negated mentions (e.g. "no non-veg") before matching affirmative categories.
    diet_scan = re.sub(
        r"\b(?:no|not|without|avoid|exclude|skip|never)\s+"
        r"(?:non[\s-]*veg(?:etarian)?|veg(?:etarian)?|jain|eggetarian)\b",
        " ",
        low,
    )
    # Only all-meat exclusions infer veg/eggetarian; single-meat exclusions ("no chicken") do not.
    has_no_nonveg = bool(
        re.search(
            r"\b(?:no|without|avoid|exclude|skip|never)\s+(?:non[\s-]*veg(?:etarian)?|meat)\b"
            r"|\bmeat[\s-]*free\b|\bmeatless\b",
            low,
        )
    )
    if re.search(r"\bjain\b", diet_scan):
        out.diet = "jain"
    elif re.search(r"\beggetarian\b", diet_scan):
        out.diet = "eggetarian"
    elif re.search(r"\b(?:vegetarian|veg)\s+only\b", diet_scan):
        out.diet = "veg"
    elif has_no_nonveg:
        out.diet = "eggetarian" if re.search(r"\bwith\s+eggs?\b", low) else "veg"
    elif re.search(r"\bnon[\s-]*veg(?:etarian)?\b", diet_scan):
        out.diet = "nonveg"
    elif re.search(r"\bveg(?:etarian)?\b", diet_scan):
        out.diet = "veg"

    # Allergen exclusions: scan full coordinated spans after each exclusion lead-in
    # (e.g., "without gluten and peanuts", "no dairy, soy or shellfish").
    _lead_re = re.compile(
        r"\b(?:no|without|exclude|avoid|allergic\s+to|allergy(?:\s+to)?|free\s+of)\b\s+",
        re.IGNORECASE,
    )
    for clause in re.split(r"[.!?;]+|\b(?:but|except|however)\b", low):
        c = clause.strip()
        if not c:
            continue
        for lead in _lead_re.finditer(c):
            span = c[lead.end() :]
            stop_m = re.search(r"\b(?:with|include|including|want|add)\b", span)
            if stop_m:
                span = span[: stop_m.start()]
            for code, pattern in _ALLERGEN_PATTERNS:
                if re.search(pattern, span) and code not in out.exclude_allergens:
                    out.exclude_allergens.append(code)
        for code, pattern in _ALLERGEN_PATTERNS:
            if (
                re.search(rf"{pattern}[\s-]*free\b", c)
                or re.search(rf"{pattern}\s+allerg(?:y|ies|ic)\b", c)
            ) and code not in out.exclude_allergens:
                out.exclude_allergens.append(code)

    # Explicit cuisine category matching (skip negated mentions and multi-cuisine "or" lists).
    cuisine_scan = re.sub(
        r"\b(?:no|not|without|avoid|exclude|skip|never|except)\s+"
        r"(?:desserts?|chinese|south[\s-]+indian|north[\s-]+indian|sea[\s-]*food|street[\s-]+food)\b",
        " ",
        low,
    )
    matched_cuisines = [name for name, pat in _CUISINE_PATTERNS if re.search(pat, cuisine_scan)]
    if len(matched_cuisines) == 1:
        out.cuisine = matched_cuisines[0]

    # Budget extraction using exact Decimal semantics (never misparse ETA/distance units!).
    _non_money_unit = (
        r"(?!\s*(?:min(?:ute)?s?|hrs?|hours?|secs?|seconds?|km|dishes?|items?|portions?))"
    )
    strict_m = re.search(
        rf"\b(?:under|below|less\s+than)\s*(?:₹|rs\.?|inr)?\s*"
        rf"([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}",
        low,
    )
    # Budget extraction requires explicit money intent so "Set it to 2." never sets ₹2 budget,
    # while "Raise it to 600." / "Increase my budget to ₹600." remain valid budget raises.
    update_budget_m = re.search(
        rf"\b(?:raise|increase|bump)(?:\s+(?:my|the|it))?"
        rf"(?:\s+(?:budget|limit|cap|spending))?\s+to\s*(?:₹|rs\.?|inr)?\s*"
        rf"([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}"
        rf"|\b(?:change|update|set)(?:\s+(?:my|the|it))?\s+"
        rf"(?:budget|limit|cap|spending)\s+to\s*(?:₹|rs\.?|inr)?\s*"
        rf"([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}"
        rf"|\b(?:change|update|set)(?:\s+(?:my|the|it))?\s+to\s+"
        rf"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}",
        low,
    )
    incl_m = re.search(
        rf"\b(?:up\s*to|at\s+most|max(?:imum)?|budget(?:\s+of|\s+is)?|within)\s*"
        rf"(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}",
        low,
    )
    if strict_m:
        parsed = _parse_decimal_safe(strict_m.group(1))
        if parsed is not None:
            if parsed == Decimal("0.00"):
                out.conflicts.append("Strict budget under ₹0.00 cannot match any dish.")
            else:
                out.requested_budget = parsed
                out.budget = parsed - Decimal("0.01")
                out.budget_strict_under = True
                if re.search(r"\b(?:actually|instead|keep\s+it|change)\b", low):
                    out.explicit_budget_change = True
    elif update_budget_m:
        raw_bud = update_budget_m.group(1) or update_budget_m.group(2) or update_budget_m.group(3)
        parsed = _parse_decimal_safe(raw_bud)
        if parsed is not None:
            out.requested_budget = parsed
            out.budget = parsed
            out.budget_strict_under = False
            out.explicit_budget_change = True
    elif incl_m:
        parsed = _parse_decimal_safe(incl_m.group(1))
        if parsed is not None:
            out.requested_budget = parsed
            out.budget = parsed
            out.budget_strict_under = False
            if re.search(r"\b(?:actually|budget\s+is)\b", low):
                out.explicit_budget_change = True

    # Explicit removal of a temporary budget filter (never match negated/kept clauses
    # or messages that simultaneously specify a numeric budget).
    if (
        out.budget is None
        and not strict_m
        and not update_budget_m
        and not incl_m
        and has_explicit_budget_reset(low)
    ):
        out.explicit_reset_budget = True

    # Delivery deadline (ETA) extraction.
    eta_within = re.search(
        r"\b(?:within|in|max(?:imum)?|at\s+most|up\s+to)\s+(\d{1,3})\s*(?:min(?:ute)?s?)\b",
        low,
    )
    eta_under = re.search(r"\b(?:under|less\s+than|below)\s+(\d{1,3})\s*(?:min(?:ute)?s?)\b", low)
    if eta_within:
        val = int(eta_within.group(1))
        if val > 0:
            out.max_eta_minutes = val
    elif eta_under:
        val = int(eta_under.group(1))
        if val > 1:
            out.max_eta_minutes = val - 1
        elif val == 1:
            out.conflicts.append("ETA under 1 minute cannot match any restaurant.")

    # Minimum restaurant rating extraction.
    rating_m = re.search(
        r"\b(?:rating|rated)\s*(?:>=?|at\s+least|above|over)?\s*([0-5](?:\.\d)?)", low
    )
    if rating_m:
        parsed_r = _parse_decimal_safe(rating_m.group(1))
        if parsed_r is not None and Decimal("0") <= parsed_r <= Decimal("5"):
            out.min_rating = parsed_r

    # Explicit numeric spice overrides take priority over qualitative vocabulary.
    num_min_m = re.search(
        r"\b(?:(?:min(?:imum)?)\s+spice(?:\s+level)?|"
        r"spice(?:\s+level)?\s*(?:>=|at\s+least|minimum|min))\s*([0-5])\b",
        low,
    )
    num_max_m = re.search(
        r"\b(?:(?:max(?:imum)?)\s+spice(?:\s+level)?|"
        r"spice(?:\s+level)?\s*(?:<=|at\s+most|maximum|max))\s*([0-5])\b",
        low,
    )
    num_eq_m = (
        None
        if (num_min_m or num_max_m)
        else re.search(r"\bspice(?:\s+level)?\s*(?:=|:|of)?\s*([0-5])\b", low)
    )
    if num_min_m:
        out.min_spice_level = int(num_min_m.group(1))
    if num_max_m:
        out.max_spice_level = int(num_max_m.group(1))
    if num_eq_m:
        val = int(num_eq_m.group(1))
        out.min_spice_level = val
        out.max_spice_level = val

    # Qualitative spice vocabulary, negation-first (EN / TA / Tanglish / Hinglish).
    if num_min_m is None and num_max_m is None and num_eq_m is None:
        if re.search(
            r"\b(?:not\s+(?:too\s+)?spicy|non[\s-]*spicy|no\s+spice|spice[\s-]*free|"
            r"zyada\s+teekha\s+nahi|teekha\s+nahi|mirch\s+nahi|"
            r"romba\s+kaaram\s+vend?am|kaaram\s+vend?am|kaaram\s+illama)\b",
            low,
        ) or re.search(
            r"(?:காரம்\s*(?:வேண்டாம்|வேணாம்|இல்லாமல்|இல்லாத)|காரமே\s*(?:வேண்டாம்|வேணாம்))",
            low,
        ):
            out.max_spice_level = 1
        elif re.search(
            r"\b(?:less\s+spicy|kam\s+teekha|thoda\s+kam\s+teekha|"
            r"kaaram\s+kammi(?:ya)?|kammi\s+kaaram|karam\s+kammi(?:ya)?)\b",
            low,
        ) or re.search(
            r"(?:காரம்\s*(?:குறைவாக|குறைவான|கம்மியா|கம்மி)|குறைந்த\s*காரம்)",
            low,
        ):
            # Resolve strict upper bound (< original_dish.spice_level) in orchestrator.
            out.less_spicy_relative = True
        elif re.search(r"\bmild(?:ly\s+spicy)?\b", low) or re.search(
            r"(?:லேசான\s*காரம்|மிதமான\s*காரமற்ற)", low
        ):
            out.max_spice_level = 2
        elif re.search(r"\b(?:medium\s+spicy?|moderately\s+spicy)\b", low) or re.search(
            r"(?:மிதமான\s*காரம்|நடுத்தர\s*காரம்)", low
        ):
            out.min_spice_level = 2
            out.max_spice_level = 3
        elif re.search(r"\b(?:very|extra|super|extremely)\s+spicy\b", low):
            out.min_spice_level = 5
        elif re.search(
            r"\b(?:highly\s+spicy|spicy|romba\s+kaaram|romba\s+karam|"
            r"adhigama?\s+kaaram|kaaram\s+adhigama?|karam\s+adhigama?|"
            r"zyada\s+teekha|bahut\s+teekha|teekha|tikha|kaaram|karam)\b",
            low,
        ) or re.search(
            r"(?:காரம்\s*(?:அதிகமாக|அதிகமான|அதிகம்)|அதிக\s*காரம்|"
            r"ரொம்ப\s*காரம்|மிகவும்\s*காரம்|காரசாரமான|காரமான|காரமா|காரம்)",
            low,
        ):
            # Issue A fix: benchmark interpretation of "spicy" / high TA/Tanglish/Hinglish is >= 4.
            out.min_spice_level = 4

    # Explicit conflict detection on spice bounds.
    if (
        out.min_spice_level is not None
        and out.max_spice_level is not None
        and out.min_spice_level > out.max_spice_level
    ):
        out.conflicts.append("Minimum spice level exceeds maximum spice level.")

    # Quantity phrases (never capture currency-prefixed budget values or time/distance units).
    qty_m = re.search(
        r"\b(?:make\s+it|(?:change|update|set)\s+(?:the\s+)?quantity\s+to|"
        r"set\s+it\s+to|add|want|order|(?:can|could|may)\s+i\s+(?:get|have)|"
        r"get\s+me|bring\s+me|i(?:\s+would|['’]d)\s+like|quantity(?:\s+to|\s+of)?)\s+"
        r"(?!(?:₹|rs\.?|inr)\s*\d)"
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b"
        r"(?!\s*(?:min(?:ute)?s?|hrs?|hours?|secs?|seconds?|km|₹|rs\.?|inr))"
        r"|\bfor\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b"
        r"(?!\s*(?:min(?:ute)?s?|hrs?|hours?|secs?|seconds?|km|₹|rs\.?|inr))"
        r"|\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
        r"(?:portions?|plates?|bowls?|servings?)\b",
        low,
    )
    if qty_m:
        raw_q = qty_m.group(1) or qty_m.group(2) or qty_m.group(3)
        parsed_q = int(raw_q) if raw_q.isdigit() else _WORD_NUMBERS.get(raw_q)
        if parsed_q is not None and 1 <= parsed_q <= 50:
            out.quantity = parsed_q

    return out


def merge_constraints(
    existing: dict[str, Any],
    delta: ExtractedConstraints,
    *,
    profile_budget: Decimal | None = None,
) -> dict[str, Any]:
    """Merge extracted NL constraint deltas onto persisted session constraints."""
    merged = dict(existing or {})
    if delta.city is not None:
        merged["city"] = delta.city
    if delta.diet is not None:
        existing_diet = str(merged.get("diet") or "").strip().lower()
        if (
            existing_diet in _DIET_STRICTNESS
            and _DIET_STRICTNESS[delta.diet] < _DIET_STRICTNESS[existing_diet]
        ):
            merged["diet"] = existing_diet
        else:
            merged["diet"] = delta.diet
    if delta.exclude_allergens:
        prev = list(merged.get("exclude_allergens") or [])
        for code in delta.exclude_allergens:
            if code not in prev:
                prev.append(code)
        merged["exclude_allergens"] = prev
    if delta.budget is not None:
        if profile_budget is not None and profile_budget < delta.budget:
            merged["budget"] = _money_str(profile_budget)
            merged["requested_budget"] = _money_str(profile_budget)
            merged["budget_strict_under"] = False
        else:
            merged["budget"] = _money_str(delta.budget)
            req = delta.requested_budget if delta.requested_budget is not None else delta.budget
            merged["requested_budget"] = _money_str(req)
            merged["budget_strict_under"] = delta.budget_strict_under
    elif delta.explicit_reset_budget:
        # Clear temporary budget override, restoring saved profile budget when present.
        if profile_budget is not None:
            merged["budget"] = _money_str(profile_budget)
            merged["requested_budget"] = _money_str(profile_budget)
            merged["budget_strict_under"] = False
        else:
            merged.pop("budget", None)
            merged.pop("requested_budget", None)
            merged.pop("budget_strict_under", None)
    elif profile_budget is not None and "budget" not in merged:
        merged["budget"] = _money_str(profile_budget)
        merged["requested_budget"] = _money_str(profile_budget)
        merged["budget_strict_under"] = False
    if delta.max_eta_minutes is not None:
        merged["max_eta_minutes"] = delta.max_eta_minutes
    if delta.min_rating is not None:
        merged["min_rating"] = f"{delta.min_rating:.1f}"
    # Preserve compatible opposing spice bound; clear only when user explicitly conflicts/flips.
    if delta.max_spice_level is not None and delta.min_spice_level is None:
        existing_min = merged.get("min_spice_level")
        if delta.less_spicy_relative or (
            existing_min is not None and delta.max_spice_level < int(existing_min)
        ):
            merged.pop("min_spice_level", None)
        merged["max_spice_level"] = delta.max_spice_level
    elif delta.min_spice_level is not None and delta.max_spice_level is None:
        existing_max = merged.get("max_spice_level")
        if existing_max is not None and delta.min_spice_level > int(existing_max):
            merged.pop("max_spice_level", None)
        merged["min_spice_level"] = delta.min_spice_level
    elif delta.min_spice_level is not None and delta.max_spice_level is not None:
        merged["min_spice_level"] = delta.min_spice_level
        merged["max_spice_level"] = delta.max_spice_level
    elif delta.less_spicy_relative:
        # Clear any stale minimum spice bound while awaiting authoritative dish resolution.
        merged.pop("min_spice_level", None)
    return merged


_DIET_STRICTNESS: dict[str, int] = {
    "nonveg": 0,
    "eggetarian": 1,
    "veg": 2,
    "jain": 3,
}


def _safe_int_arg(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"Invalid numeric value for '{field_name}'.")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"'{field_name}' must be an integer.")
    if isinstance(value, str):
        stripped = value.strip()
        if not re.fullmatch(r"\d+", stripped):
            raise ValueError(f"Invalid integer string for '{field_name}'.")
        return int(stripped)
    return int(value)


def enforce_effective_constraints(
    tool_args: dict[str, Any],
    active: dict[str, Any],
    *,
    is_search: bool = False,
    is_menu: bool = False,
    allow_constraint_change: bool = False,
    user_budget: Decimal | None = None,
    turn_quantity: int | None = None,
    turn_cuisine: str | None = None,
) -> dict[str, Any]:
    """Enforce active constraints across search_restaurants, get_menu, add_to_cart & preview_order.

    Model-generated arguments can tighten restrictions but never relax active budget, ETA, diet,
    allergen exclusions, city, open_only, explicit turn quantity, or explicit turn cuisine.
    Raises ValueError on malformed numeric arguments.
    Projects only schema-supported fields (e.g. MenuInput forbids max_eta_minutes).
    """
    out = dict(tool_args or {})
    if is_search:
        out["open_only"] = True
        if active.get("city"):
            out["city"] = active["city"]
        if turn_quantity is not None and 1 <= turn_quantity <= 50:
            out["quantity"] = turn_quantity
        if turn_cuisine is not None:
            out["cuisine"] = turn_cuisine
    elif not allow_constraint_change and out.get("reset_order_constraints"):
        out["reset_order_constraints"] = False

    # Diet intersects strictly (never relax e.g. veg -> nonveg).
    active_diet = str(active.get("diet") or "").strip().lower()
    model_diet = str(out.get("diet") or "").strip().lower()
    if active_diet in _DIET_STRICTNESS:
        if model_diet in _DIET_STRICTNESS and (
            _DIET_STRICTNESS[model_diet] > _DIET_STRICTNESS[active_diet]
        ):
            out["diet"] = model_diet
        else:
            out["diet"] = active_diet

    # Allergen exclusions strictly union.
    active_allergens = list(active.get("exclude_allergens") or [])
    if active_allergens:
        model_allergens = list(out.get("exclude_allergens") or [])
        for code in active_allergens:
            if code not in model_allergens:
                model_allergens.append(code)
        out["exclude_allergens"] = model_allergens

    # Budget: smallest valid cap wins (model can never invent a higher budget).
    # Drop non-numeric model placeholders (e.g., "none", "unlimited") so Pydantic never 422s.
    raw_model_budget = out.get("budget")
    model_cap = _parse_decimal_safe(str(raw_model_budget)) if raw_model_budget is not None else None
    if raw_model_budget is not None and model_cap is None:
        out.pop("budget", None)
    cap_source = user_budget if (allow_constraint_change and user_budget is not None) else None
    if cap_source is not None:
        effective = min(cap_source, model_cap) if model_cap is not None else cap_source
        out["budget"] = _money_str(effective)
    elif active.get("budget") is not None:
        active_cap = _parse_decimal_safe(str(active["budget"]))
        if active_cap is not None:
            effective = min(active_cap, model_cap) if model_cap is not None else active_cap
            out["budget"] = _money_str(effective)

    # ETA: validate unconditionally and tighten with active deadline — skip projecting onto
    # MenuInput (get_menu has extra="forbid" and no max_eta_minutes field; filtered post-fetch).
    if is_menu:
        out.pop("max_eta_minutes", None)
    else:
        m_raw = out.get("max_eta_minutes")
        if is_search or active.get("max_eta_minutes") is not None or m_raw is not None:
            if active.get("max_eta_minutes") is not None:
                a_eta = _safe_int_arg(active["max_eta_minutes"], field_name="max_eta_minutes")
                if m_raw is not None:
                    m_eta = _safe_int_arg(m_raw, field_name="max_eta_minutes")
                    out["max_eta_minutes"] = min(a_eta, m_eta)
                else:
                    out["max_eta_minutes"] = a_eta
            elif m_raw is not None:
                out["max_eta_minutes"] = _safe_int_arg(m_raw, field_name="max_eta_minutes")

    if is_search:
        a_min_raw = active.get("min_spice_level")
        a_max_raw = active.get("max_spice_level")
        m_min_raw = out.get("min_spice_level")
        m_max_raw = out.get("max_spice_level")
        a_min = (
            _safe_int_arg(a_min_raw, field_name="min_spice_level")
            if a_min_raw is not None
            else None
        )
        a_max = (
            _safe_int_arg(a_max_raw, field_name="max_spice_level")
            if a_max_raw is not None
            else None
        )
        m_min = (
            _safe_int_arg(m_min_raw, field_name="min_spice_level")
            if m_min_raw is not None
            else None
        )
        m_max = (
            _safe_int_arg(m_max_raw, field_name="max_spice_level")
            if m_max_raw is not None
            else None
        )

        eff_min = (
            max(a_min, m_min)
            if (a_min is not None and m_min is not None)
            else (a_min if a_min is not None else m_min)
        )
        eff_max = (
            min(a_max, m_max)
            if (a_max is not None and m_max is not None)
            else (a_max if a_max is not None else m_max)
        )
        # Never drop an active spice bound when model args conflict with active range.
        if eff_min is not None and eff_max is not None and eff_min > eff_max:
            eff_min = a_min
            eff_max = a_max
        if eff_min is not None:
            out["min_spice_level"] = eff_min
        elif "min_spice_level" in out:
            out.pop("min_spice_level", None)
        if eff_max is not None:
            out["max_spice_level"] = eff_max
        elif "max_spice_level" in out:
            out.pop("max_spice_level", None)

        if active.get("min_rating") is not None:
            a_rat = _parse_decimal_safe(str(active["min_rating"]))
            if a_rat is not None:
                m_rat = (
                    _parse_decimal_safe(str(out["min_rating"]))
                    if out.get("min_rating") is not None
                    else None
                )
                out["min_rating"] = f"{(max(a_rat, m_rat) if m_rat is not None else a_rat):.1f}"

    return out


def enforce_search_constraints(
    tool_args: dict[str, Any],
    active: dict[str, Any],
) -> dict[str, Any]:
    """Validate and tighten model-generated search_restaurants args against active constraints."""
    return enforce_effective_constraints(tool_args, active, is_search=True)


# ---------------------------------------------------------------------------
# Strict deterministic intent & approval classifiers (never trust model text!)
# ---------------------------------------------------------------------------

_NEGATIVE_OR_CONDITIONAL_RE = re.compile(
    r"\b(?:no|not|don'?t|do\s+not|wait|later|maybe|perhaps|if|unless|but|except|"
    r"however|change|edit|modify|add|remove|swap|replace|cancel|stop|hold|never|"
    r"what\s+if|should\s+i|could\s+i|can\s+you)\b",
    re.IGNORECASE,
)
_EXPLICIT_YES_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|"
    r"(?:confirm(?:ed)?|approve(?:d)?)(?:\s+(?:it|the\s+order|my\s+order))?|"
    r"go\s+ahead|place\s+(?:it|the\s+order|my\s+order)|proceed|do\s+it)"
    r"(?:[\s,!.]*(?:please|"
    r"(?:confirm(?:ed)?|approve(?:d)?)(?:\s+(?:it|the\s+order|my\s+order))?|"
    r"go\s+ahead|place\s+(?:it|the\s+order|my\s+order)|proceed|"
    r"i\s+confirm|i\s+approve))*[\s.!]*$",
    re.IGNORECASE,
)
_EXPLICIT_NO_RE = re.compile(
    r"^(?:no|nope|cancel\s+preview|don'?t\s+order|do\s+not\s+order|reject|stop|never\s*mind|"
    r"not\s+now)[\s.!]*$",
    re.IGNORECASE,
)


def parse_approval_text(text: str) -> Literal["approve", "reject", "other"]:
    """Accept ONLY standalone unambiguous affirmative/negative turns as approval signals."""
    cleaned = normalize_for_intent(text)
    if not cleaned or "?" in cleaned:
        return "other"
    if _EXPLICIT_NO_RE.match(cleaned):
        return "reject"
    if _NEGATIVE_OR_CONDITIONAL_RE.search(cleaned):
        return "other"
    if _EXPLICIT_YES_RE.match(cleaned):
        return "approve"
    return "other"


def is_search_only_intent(text: str) -> bool:
    """Return True when the user asked only to browse/find options (blocks model mutations)."""
    low = normalize_for_intent(text).lower()
    if re.search(
        r"\b(?:add|put|cart|order|checkout|place|buy|remove|delete|drop|swap|replace|"
        r"make\s+it|cancel|clear)\b",
        low,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:find|search|show|suggest|recommend|browse|looking\s+for|anything|"
            r"options?|menu|hungry|under|spicy|veg|jain|cheaper|faster|"
            r"dikhao|kaattu|teekha|kaaram|karam)\b",
            low,
        )
        or re.search(r"(?:சஜஸ்ட்|காட்டு|பரிந்துரை|காரம்|காரமான)", low)
    )


_VAGUE_DISCOVERY_RE = re.compile(
    r"^(?:(?:show|give|find|get|suggest|recommend)(?:\s+me)?\s+)?"
    r"(?:(?:something|anything)\s+(?:nice|good|tasty|yummy|delicious|different|new)"
    r"|surprise\s+me|what\s+should\s+i\s+(?:eat|order)"
    r"|recommend\s+something|i(?:'m|\s+am)\s+hungry|feed\s+me|pick\s+something)"
    r"[\s.!]*$",
    re.IGNORECASE,
)


def is_vague_discovery_intent(
    text: str,
    *,
    delta: ExtractedConstraints,
    has_prior_options: bool = False,
) -> bool:
    """True when a discovery message specifies no dish, cuisine, budget, spice, ETA, or filter."""
    if has_prior_options:
        return False
    cleaned = normalize_for_intent(text)
    if not cleaned or "?" in cleaned or re.search(r"\b(?:d\d{4}|r\d{3})\b", cleaned, re.I):
        return False
    if any(
        (
            delta.city,
            delta.diet,
            delta.exclude_allergens,
            delta.budget is not None,
            delta.max_eta_minutes is not None,
            delta.min_spice_level is not None,
            delta.max_spice_level is not None,
            delta.less_spicy_relative,
            delta.min_rating is not None,
            delta.cuisine,
            delta.quantity is not None,
        )
    ):
        return False
    return _VAGUE_DISCOVERY_RE.fullmatch(cleaned) is not None


def is_preview_only_intent(text: str) -> bool:
    """True when the user asked only to preview/checkout without mutating cart items."""
    low = normalize_for_intent(text).lower()
    if re.search(
        r"\b(?:add|put|remove|delete|drop|swap|replace|change|make\s+it|clear|empty|cancel)\b",
        low,
    ):
        return False
    return is_checkout_intent(low)


def is_checkout_intent(text: str) -> bool:
    low = normalize_for_intent(text).lower()
    if re.search(r"\b(?:don'?t|do\s+not|not\s+yet|cancel|preview\s+off)\b", low):
        return False
    return bool(
        re.search(
            r"\b(?:checkout|check\s+out|place\s+(?:the\s+|my\s+)?order|preview\s+(?:the\s+|my\s+)?"
            r"order|ready\s+to\s+order|confirm\s+order|order\s+now)\b",
            low,
        )
    )


def is_cart_view_intent(text: str) -> bool:
    low = normalize_for_intent(text).lower()
    return bool(
        re.match(
            r"^(?:what(?:'s|\s+is)\s+in\s+my\s+cart|show(?:\s+me)?\s+my\s+cart|view\s+cart|"
            r"my\s+cart|check\s+cart)[\s.?!]*$",
            low,
        )
    )


def is_track_intent(text: str) -> bool:
    low = normalize_for_intent(text).lower()
    return bool(
        re.search(
            r"\b(?:where\s+is\s+my\s+(?:food|order|(?:latest|previous|last|earlier|older)\s+order)|"
            r"track(?:\s+my|\s+the)?(?:\s+(?:latest|current|previous|last|earlier|older))?\s+order|"
            r"order\s+status|"
            r"status\s+of\s+my(?:\s+(?:latest|current|previous|last|earlier|older))?\s+order|"
            r"has\s+the\s+restaurant\s+accepted|"
            r"can\s+i\s+(?:still\s+)?cancel\s+(?:it|my(?:\s+(?:latest|previous|last|earlier|older))?\s+order|the\s+order|this\s+order)|"
            r"what\s+happened\s+to\s+my(?:\s+(?:latest|previous|last|earlier|older))?\s+order)\b",
            low,
        )
    )


_CLAUSE_NEGATION_RE = re.compile(
    r"\b(?:don'?t|do\s+not|never|not|without|skip|keep|avoid|can\s+i|could\s+i|should\s+i|"
    r"no\s+longer|stop|abort)\b",
    re.IGNORECASE,
)
_UNCERTAINTY_OR_CONDITION_RE = re.compile(
    r"\b(?:maybe|perhaps|might|probably|possibly|unsure|not\s+sure|thinking\s+about|"
    r"wonder(?:ing)?|if|unless|in\s+case|suppose|hypothetical(?:ly)?|only\s+if|"
    r"only\s+after|only\s+when|after\s+i\s+confirm|when\s+i\s+confirm|once\s+i\s+confirm|"
    r"until\s+i\s+confirm|what\s+happens|whether)\b",
    re.IGNORECASE,
)
# Only a complete imperative can grant cancellation authority. Everything
# outside this grammar stays read-only, even when a clause contains "cancel".
_CANCEL_COMMAND = re.compile(
    r"(?:please[ ,]+)?cancel\s+(?:it|(?:(?:my|the|this|that)\s+)?"
    r"(?:(?:latest|current|previous|last|earlier|older)\s+)?order"
    r"(?:\s+(?:(?:id|ref(?:erence)?)\s+)?#?[a-f0-9]{8}"
    r"(?:-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}|(?:…|\.{3})[a-f0-9]{4}))?)"
    r"(?:\s+(?:now|immediately))?(?:,?\s+please)?[.!]*",
    re.IGNORECASE,
)


def _clause_is_affirmative(text: str, action_pattern: str) -> bool:
    """True only when an unambiguous, unconditional clause asserts action_pattern."""
    cleaned = normalize_for_intent(text)
    if not cleaned or "?" in cleaned or _UNCERTAINTY_OR_CONDITION_RE.search(cleaned):
        return False
    for clause in re.split(r"[.!;,]+|\bbut\b", cleaned, flags=re.IGNORECASE):
        c = clause.strip()
        if not c or not re.search(action_pattern, c, re.IGNORECASE):
            continue
        return not _CLAUSE_NEGATION_RE.search(c)
    return False


def is_cancel_order_intent(text: str) -> bool:
    return _CANCEL_COMMAND.fullmatch(normalize_for_intent(text)) is not None


def is_ambiguous_cancel_mention(text: str) -> bool:
    """True when text mentions cancelling an order without clear authorization or clear refusal."""
    cleaned = normalize_for_intent(text)
    low = cleaned.lower()
    if not re.search(r"\bcancell?(?:ed|ing)?\b", low):
        return False
    if not re.search(r"\b(?:order|it|if|unless|confirm|when|after)\b", low):
        return False
    if is_cancel_order_intent(cleaned) or is_track_intent(cleaned):
        return False
    # Clear unconditional refusal needs no clarification question.
    if re.search(
        r"\b(?:don'?t|do\s+not|never|no\s+longer)\s+"
        r"(?:want\s+(?:to\s+|my\s+order\s+)?)?cancell?(?:ed|ing)?\b",
        low,
    ):
        return False
    return not re.search(r"\b(?:but\s+keep\s+it|keep\s+it\s+now)\b", low)


def is_cancellation_authorized(text: str) -> bool:
    """True strictly when an affirmative non-question user clause authorizes cancellation."""
    return is_cancel_order_intent(text)


_ADDR_ABBREVS = frozenset(
    {
        "st",
        "rd",
        "ave",
        "blvd",
        "ln",
        "dr",
        "ct",
        "pl",
        "sq",
        "apt",
        "no",
        "bldg",
        "fl",
        "ext",
        "sec",
        "mr",
        "mrs",
        "ms",
        "sr",
        "jr",
        "mt",
        "ft",
        "opp",
        "nr",
        "blk",
    }
)
_ADDR_CLAUSE_BREAK_WORDS = frozenset(
    {"preview", "checkout", "please", "cancel", "track", "confirm", "and", "then"}
)


def _split_address_clauses(text: str) -> list[str]:
    """Split on clause/sentence breaks while preserving periods inside addresses (e.g. St.)."""
    clauses: list[str] = []
    for block in re.split(r"[;!?\n]+", text):
        start = 0
        for m in re.finditer(r"\.(?=\s|$)", block):
            pos = m.start()
            if pos == len(block) - 1:
                continue
            before = block[start:pos]
            after = block[m.end() :].lstrip()
            last_word_m = re.search(r"([A-Za-z]+)$", before)
            next_word_m = re.match(r"([A-Za-z]+)", after)
            last_word = last_word_m.group(1) if last_word_m else ""
            next_word = next_word_m.group(1).lower() if next_word_m else ""
            if (
                last_word.lower() in _ADDR_ABBREVS or len(last_word) == 1
            ) and next_word not in _ADDR_CLAUSE_BREAK_WORDS:
                continue
            clauses.append(block[start:pos].strip())
            start = m.end()
        clauses.append(block[start:].strip())
    return [c for c in clauses if c]


def extract_explicit_delivery_address(text: str) -> str | None:
    """Extract a delivery address ONLY when explicitly stated by the user in this turn."""
    cleaned = normalize_for_intent(text)
    if not cleaned or "?" in cleaned:
        return None
    if _UNCERTAINTY_OR_CONDITION_RE.search(cleaned):
        return None
    address = None
    for clause in _split_address_clauses(cleaned):
        c = clause.strip()
        if re.fullmatch(
            r"(?:please )?(?:preview (?:my |the )?order|checkout)(?: please)?\.?", c, re.I
        ):
            continue
        m = re.fullmatch(
            r"(?:please[ ,]+)?(?:deliver(?:\s+it)?\s+to|(?:change|update|set)(?:\s+my)?"
            r"\s+delivery\s+address\s+to|(?:my\s+)?(?:delivery\s+)?address(?:\s+is|\s*:)"
            r"|ship(?:\s+it)?\s+to|drop(?:\s+it)?\s+at|send(?:\s+it)?\s+to)\s+(.+)",
            c,
            re.I,
        )
        if not m or address or _CLAUSE_NEGATION_RE.search(c):
            return None
        address = m[1].strip().strip(".,;:\"'")
        if not 5 <= len(address) <= 500 or address.lower() in {
            "me",
            "here",
            "there",
            "home",
            "work",
            "office",
        }:
            return None
    return address


@dataclass(frozen=True, slots=True)
class TurnPermissions:
    """Deterministic per-turn write permissions derived strictly from current user text."""

    allow_cart_mutation: bool
    allow_constraint_change: bool
    allow_preview: bool
    allow_cancel: bool
    is_preview_request: bool
    is_search_only: bool


_CART_MUTATION_CLAUSE_RE = re.compile(
    r"\b(?:add|put|append|include|swap|replace|remove|delete|drop|clear|empty|"
    r"make\s+it|set\s+(?:it|the\s+quantity|quantity)|change\s+(?:the\s+)?quantity|"
    r"update\s+(?:the\s+)?quantity|increase\s+(?:the\s+)?quantity|"
    r"decrease\s+(?:the\s+)?quantity|reduce\s+(?:the\s+)?quantity|"
    r"buy|grab|take\s+(?:one|two|three|\d+)|add\s+another)\b",
    re.IGNORECASE,
)
_CONSTRAINT_CHANGE_CLAUSE_RE = re.compile(
    r"\b(?:(?:raise|increase|bump)(?:\s+(?:my|the|it))?"
    r"(?:\s+(?:budget|limit|cap|spending))?\s+to\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d{1,2})?|"
    r"(?:change|update|set)(?:\s+(?:my|the|it))?\s+"
    r"(?:budget|limit|cap|spending)\s+to|"
    r"(?:change|update|set)(?:\s+(?:my|the|it))?\s+to\s+(?:₹|rs\.?|inr)\s*[\d,]+(?:\.\d{1,2})?|"
    r"actually\s+(?:my\s+)?budget|reset\s+(?:order\s+)?constraints?)\b",
    re.IGNORECASE,
)
_PREVIEW_PHRASE_RE = re.compile(
    r"\b(?:preview|checkout|check\s+out|order\s+preview|show\s+(?:me\s+)?(?:the\s+|my\s+)?"
    r"(?:order\s+)?(?:preview|total|cost)|total\s+cost|tell\s+me\s+the\s+cost|"
    r"before\s+(?:ordering|placing)|ready\s+to\s+order|confirm\s+order)\b",
    re.IGNORECASE,
)


_BUDGET_RESET_RE = re.compile(
    r"\b(?:"
    r"no\s+(?:budget|price|cost|spending)(?:\s+(?:limit|cap|filter|restriction))?|"
    r"without\s+(?:a\s+|any\s+)?(?:budget|price|cost|spending)(?:\s+(?:limit|cap|filter))?|"
    r"any\s+(?:price|budget|cost)|"
    r"(?:unlimited|unrestricted)\s+(?:budget|price)|"
    r"(?:remove|clear|drop|reset|forget|ignore|lift|waive)\s+"
    r"(?:the\s+|my\s+|that\s+|this\s+|any\s+|temporary\s+)?"
    r"(?:budget|price|cost|spending)(?:\s+(?:limit|cap|filter|restriction))?"
    r")\b",
    re.IGNORECASE,
)
_BUDGET_RESET_GUARD_RE = re.compile(
    r"\b(?:don'?t|do\s+not|never|keep|retain|preserve)\s+"
    r"(?:(?:remove|clear|drop|reset|forget|ignore|lift|waive|the|my|that|this|any)\s+)*"
    r"(?:budget|price|cost|spending)\b",
    re.IGNORECASE,
)


def has_explicit_budget_reset(text: str) -> bool:
    """Return True only for affirmative requests removing a temporary budget/price limit."""
    low = normalize_for_intent(text).lower()
    if not low or _BUDGET_RESET_GUARD_RE.search(low):
        return False
    return bool(_BUDGET_RESET_RE.search(low))


def is_ambiguous_budget_relaxation(text: str, *, has_active_budget: bool) -> bool:
    """Detect phrases like 'give all spicy foods' while a temporary budget filter is active."""
    if not has_active_budget:
        return False
    low = normalize_for_intent(text).lower()
    if has_explicit_budget_reset(low):
        return False
    return bool(
        re.search(
            r"\b(?:(?:give|show|list|find)(?:\s+me)?\s+all|"
            r"all\s+(?:the\s+)?(?:spicy|mild|veg|vegetarian|jain|eggetarian|non[\s-]*veg|"
            r"options?|dishes?|foods?|items?|restaurants?))\b",
            low,
        )
    )


def classify_turn_permissions(text: str) -> TurnPermissions:
    """Default-deny write authorization: a model proposal alone never authorizes a mutation."""
    cleaned = normalize_for_intent(text)
    if not cleaned:
        return TurnPermissions(False, False, False, False, False, False)

    is_question = "?" in cleaned
    is_uncertain = bool(_UNCERTAINTY_OR_CONDITION_RE.search(cleaned))
    clauses = [
        c.strip()
        for c in re.split(r"[.!;,]+|\b(?:but|and|then)\b", cleaned, flags=re.IGNORECASE)
        if c.strip()
    ]
    allow_cart = False
    allow_constraints = False
    if not is_question and not is_uncertain:
        for c in clauses:
            if _CLAUSE_NEGATION_RE.search(c):
                continue
            # Never let "remove budget limit" authorize a cart mutation!
            if has_explicit_budget_reset(c):
                c_without_budget = _BUDGET_RESET_RE.sub(" ", c).strip()
                if not c_without_budget:
                    continue
                if not _CART_MUTATION_CLAUSE_RE.search(c_without_budget):
                    continue
                c = c_without_budget
            if _CONSTRAINT_CHANGE_CLAUSE_RE.search(c):
                allow_constraints = True
                allow_cart = True
            elif _CART_MUTATION_CLAUSE_RE.search(c) or re.match(
                r"^(?:order|want)\s+(?!preview\b|status\b|tracking\b).+", c, re.I
            ):
                allow_cart = True

    has_preview_phrase = bool(_PREVIEW_PHRASE_RE.search(cleaned)) and not re.search(
        r"\b(?:don'?t|do\s+not)\s+preview\b", cleaned, re.IGNORECASE
    )
    allow_cancel = is_cancellation_authorized(cleaned)
    is_search_only = (
        (is_search_only_intent(cleaned) or has_explicit_budget_reset(cleaned))
        and not allow_cart
        and not allow_cancel
    )
    return TurnPermissions(
        allow_cart_mutation=allow_cart,
        allow_constraint_change=allow_constraints,
        allow_preview=has_preview_phrase or allow_cart,
        allow_cancel=allow_cancel,
        is_preview_request=has_preview_phrase and not allow_cart,
        is_search_only=is_search_only,
    )


def parse_remove_target(
    text: str,
) -> tuple[Literal["dish_id", "ordinal", "pronoun", "name"], str | int | None]:
    """Parse a deterministic removal request strictly without unrelated sole-item fallbacks."""
    low = normalize_for_intent(text).lower()
    did_m = re.search(r"\b(d\d{4})\b", low)
    if did_m:
        return "dish_id", did_m.group(1).upper()
    ord_pattern = "|".join(re.escape(k) for k in _ORDINALS)
    ord_m = re.search(
        rf"\b(?:remove|delete|drop|take\s+off)\s+(?:the\s+|my\s+)?({ord_pattern})"
        rf"(?:\s+(?:item|dish|line|one|option))?\b",
        low,
    )
    if ord_m:
        return "ordinal", _ORDINALS[ord_m.group(1)]
    if re.search(
        r"\b(?:remove|delete|drop|take)\s+(?:it|that|this|one|that\s+one|this\s+one|"
        r"the\s+item|the\s+dish|one\s+off)\b|\bminus\s+one\b",
        low,
    ):
        return "pronoun", None
    m = re.search(
        r"\b(?:remove|delete|drop)\s+(?:the\s+|my\s+)?([a-z0-9\s-]{2,50}?)"
        r"(?:\s+(?:from\s+(?:my\s+)?cart|please|now|actually))?[.!]*$",
        low,
    )
    if m:
        phrase = re.sub(r"\b(?:please|actually|item|dish|one)\b", "", m.group(1)).strip()
        if phrase:
            return "name", phrase
    return "name", None


def is_reset_intent(text: str) -> bool:
    return _clause_is_affirmative(
        text,
        r"\b(?:forget\s+that|start\s+(?:again|over)|new\s+conversation|reset\s+chat)\b",
    )


def is_explicit_cart_clear_intent(text: str) -> bool:
    return _clause_is_affirmative(text, r"\b(?:clear|empty)\s+(?:my\s+|the\s+)?cart\b")


def is_make_it_quantity_intent(text: str) -> int | None:
    low = normalize_for_intent(text).lower()
    if re.search(r"\b(?:budget|under|below|up\s*to|within|rs\.?|inr)\b|₹", low):
        return None
    m = re.match(
        r"^(?:actually\s+)?(?:make\s+it|set\s+it\s+to|"
        r"(?:change|update|set)\s+(?:the\s+)?quantity\s+to)\s+"
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)(?:\s+portions?)?[\s.!]*$",
        low,
    )
    if not m:
        return None
    raw = m.group(1)
    qty = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw)
    return qty if qty is not None and qty > 0 else None


def is_remove_one_intent(text: str) -> bool:
    return _clause_is_affirmative(
        text, r"\b(?:remove\s+one|drop\s+one|take\s+one\s+off|minus\s+one)\b"
    )


def is_remove_referenced_intent(text: str) -> bool:
    return _clause_is_affirmative(
        text,
        r"\b(?:remove\s+(?:that|it|the\s+\w+)|delete\s+(?:that|it|the\s+\w+)|"
        r"drop\s+(?:that|it|the\s+\w+))\b",
    )


def authorize_cart_mutation_args(
    *,
    user_text: str,
    args: dict[str, Any],
    allow_constraint_change: bool,
    resolved_dish_id: str | None = None,
    resolved_restaurant_id: str | None = None,
    cart_restaurant_id: str | None = None,
    cart_dish_ids: set[str] | None = None,
    less_spicy_relative: bool = False,
    pending_operation: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Bind LLM-proposed add_to_cart args strictly to explicit user intent and context."""
    cleaned = normalize_for_intent(user_text)
    low = cleaned.lower()
    mode = str(args.get("mode") or "increment").strip().lower()

    # Validated answer to a server-stored pending cart clarification inherits its exact op/qty.
    if pending_operation is not None:
        po_mode = str(pending_operation.get("mode") or "").strip().lower()
        po_did = str(pending_operation.get("dish_id") or "").strip().upper()
        po_qty = pending_operation.get("quantity")
        arg_did = str(args.get("dish_id") or "").strip().upper()
        arg_qty = 1 if args.get("quantity") is None else args.get("quantity")
        arg_rest = str(args.get("restaurant_id") or "").strip().upper()
        if po_mode and mode != po_mode:
            return (
                False,
                f"Clarification authorized '{po_mode}', not '{mode}'.",
            )
        if po_did and arg_did != po_did:
            return (
                False,
                f"Clarification authorized {po_did}, not {arg_did}.",
            )
        if isinstance(arg_qty, bool) or not isinstance(arg_qty, int):
            return False, "Cart quantity must be an exact integer."
        if po_qty is not None and arg_qty != int(po_qty):
            return (
                False,
                f"Clarification authorized quantity {po_qty}, not {arg_qty}.",
            )
        if arg_rest:
            allowed_rests = {r.upper() for r in (resolved_restaurant_id, cart_restaurant_id) if r}
            if allowed_rests and arg_rest not in allowed_rests:
                return (
                    False,
                    f"Refusing silent restaurant change to {arg_rest} without explicit consent.",
                )
        return True, None

    absolute = re.search(r"\b(?:make\s+it|set|(?:change|update)\s+(?:the\s+)?quantity)\b", low)
    if mode == "set" and not absolute:
        return False, "An exact quantity update requires an explicit set request."
    if mode == "increment" and absolute and not re.search(r"\badd\b", low):
        return False, "An exact quantity request cannot increment a line."
    if mode == "clear":
        if not is_explicit_cart_clear_intent(cleaned):
            return False, "Clearing your cart requires an explicit request to clear the cart."
        return True, None

    if mode == "set_constraints":
        if not allow_constraint_change:
            return False, "Changing order constraints requires an explicit request."
        return True, None

    if mode == "remove":
        if not _clause_is_affirmative(cleaned, r"\b(?:remove|delete|drop|take\s+off)\b"):
            return False, "Removing a dish requires an explicit removal request."
    elif mode == "replace":
        if not less_spicy_relative and not _clause_is_affirmative(
            cleaned, r"\b(?:replace|swap|switch\s+to|change\s+(?:it\s+)?to|instead)\b"
        ):
            return False, "Replacing a cart item requires an explicit swap or replace request."
        rep_old = str(args.get("replace_dish_id") or "").upper()
        rep_arg = str(args.get("dish_id") or "").upper()
        rep_body = re.split(r"\b(?:replace|swap|switch|change)\b", low, maxsplit=1)[-1]
        if re.search(r"\b(?:with|for|to)\b", rep_body):
            source, _, target = re.split(r"\b(with|for|to)\b", rep_body, maxsplit=1)
        else:
            source, target = rep_body, ""
        sources = [d.upper() for d in re.findall(r"\bd\d{4}\b", source)]
        targets = [d.upper() for d in re.findall(r"\bd\d{4}\b", target)]
        if (sources and sources != [rep_old]) or (targets and targets != [rep_arg]):
            return False, "The replacement does not match your requested dishes."
        if not sources and cart_dish_ids and len(cart_dish_ids) > 1:
            return False, "Which cart item would you like to replace?"
        if cart_dish_ids is not None and rep_old and rep_old not in cart_dish_ids:
            return False, f"Cannot replace {rep_old} because it is not in your current cart."
    elif mode in {"increment", "set"}:
        if not _clause_is_affirmative(
            cleaned,
            r"\b(?:add|put|append|include|make\s+it|set\s+(?:it|the\s+quantity|quantity)|"
            r"(?:change|update|increase|decrease|reduce)\s+(?:the\s+)?quantity|"
            r"buy|grab|order|want|take\s+(?:one|two|three|\d+)|add\s+another)\b",
        ):
            return False, "Modifying cart items requires an explicit affirmative request."
    else:
        return False, f"Unsupported cart operation '{mode}'."

    explicit_dish_ids = [m.group(1).upper() for m in re.finditer(r"\b(d\d{4})\b", low)]
    arg_dish_id = str(args.get("dish_id") or "").upper()
    or_alternatives = [seg.strip() for seg in re.split(r"\bor\b", low) if seg.strip()]
    has_unconstrained_or_dish = len(or_alternatives) > 1 and any(
        not re.search(r"\bd\d{4}\b", seg)
        and not re.search(
            r"\b(?:show|view|check|get|browse|see)\s+(?:me\s+)?(?:the\s+)?(?:menu|cart|orders?)\b",
            seg,
        )
        and bool(re.search(r"\b(?:dish|item|option|alternative|something|anything|another)\b", seg))
        for seg in or_alternatives
    )
    if mode in {"increment", "set", "remove"} and explicit_dish_ids:
        if arg_dish_id and arg_dish_id not in explicit_dish_ids and not has_unconstrained_or_dish:
            return (
                False,
                f"Requested dish {explicit_dish_ids[0]} does not match proposed {arg_dish_id}.",
            )
    elif (
        mode == "replace"
        and len(explicit_dish_ids) >= 2
        and arg_dish_id
        and arg_dish_id not in explicit_dish_ids
    ):
        return (
            False,
            "Proposed replacement dish does not match the dish IDs you specified.",
        )

    if (
        resolved_dish_id is not None
        and mode in {"increment", "set"}
        and arg_dish_id != resolved_dish_id
    ):
        return (
            False,
            f"Your selection resolved to {resolved_dish_id}; refusing switch to {arg_dish_id}.",
        )

    # Guard against silent cross-restaurant switches (ignoring menu-only browse references).
    menu_only_rest_ids = {
        (m.group(1) or m.group(2)).upper()
        for m in re.finditer(
            r"\b(?:check|show|get|view|browse)\s+(r\d{3})\s+menu\b|"
            r"\bmenu\s+(?:of|for|at|from)\s+(r\d{3})\b",
            low,
        )
    }
    explicit_rest_ids = {
        m.group(1).upper() for m in re.finditer(r"\b(r\d{3})\b", low)
    } - menu_only_rest_ids
    arg_rest_id = str(args.get("restaurant_id") or "").upper()
    if arg_rest_id:
        allowed_rests = set(explicit_rest_ids)
        if resolved_restaurant_id:
            allowed_rests.add(resolved_restaurant_id.upper())
        if cart_restaurant_id:
            allowed_rests.add(cart_restaurant_id.upper())
        if allowed_rests and arg_rest_id not in allowed_rests:
            return (
                False,
                f"Refusing silent restaurant change to {arg_rest_id} without explicit consent.",
            )

    # Guard exact quantity per dish/clause (prevents "add 2 D0001 and add 3 D0002" mismatch).
    if mode in {"increment", "set"}:
        proposed_qty = 1 if args.get("quantity") is None else args.get("quantity")
        if isinstance(proposed_qty, bool) or not isinstance(proposed_qty, int):
            return False, "Cart quantity must be an exact integer."
        action_clauses = [
            seg.strip() for seg in re.split(r"[.!;\n]+|\b(?:and|then)\b|,", low) if seg.strip()
        ]
        qty_scan_text = low
        dish_clause_qty_override: int | None = None
        if arg_dish_id:
            dish_pat = re.escape(arg_dish_id.lower())
            dish_clauses = [c for c in action_clauses if re.search(rf"\b{dish_pat}\b", c)]
            if dish_clauses:
                qty_scan_text = " ; ".join(dish_clauses)
                # Handle "2 portions of D0002" / "3 D0002" inside an "or" branch without a verb.
                for dc in dish_clauses:
                    for alt in re.split(r"\bor\b", dc):
                        if re.search(rf"\b{dish_pat}\b", alt):
                            direct_m = re.search(
                                rf"\b(\d+|one|a|an|two|three|four|five|six|seven|eight|nine|ten)"
                                rf"(?:\s+(?:portions?|plates?|bowls?|x))?(?:\s+of)?\s+{dish_pat}\b",
                                alt,
                            )
                            if direct_m:
                                raw_d = direct_m.group(1)
                                dish_clause_qty_override = (
                                    int(raw_d) if raw_d.isdigit() else _WORD_NUMBERS.get(raw_d)
                                )
                                break
        qty_count_m = re.search(
            r"\b(?:set|change|update)\s+(?:the\s+)?quantity\s+(?:of|for)\s+\S+\s+to\s+"
            r"(\d+|one|a|an|two|three|four|five|six|seven|eight|nine|ten)\b"
            r"|\b(?:add|put|buy|grab|order|want|make\s+it|"
            r"(?:set|change|update)\s+(?:it|the\s+quantity|quantity)\s+to|take)\s+"
            r"(?!(?:₹|rs\.?|inr)\s*\d)"
            r"(\d+|one|a|an|two|three|four|five|six|seven|eight|nine|ten)\b",
            qty_scan_text,
        )
        expected_qty: int | None = None
        if dish_clause_qty_override is not None:
            expected_qty = dish_clause_qty_override
        elif qty_count_m:
            raw_c = qty_count_m.group(1) or qty_count_m.group(2)
            expected_qty = int(raw_c) if raw_c.isdigit() else _WORD_NUMBERS.get(raw_c)
        if expected_qty is not None:
            allowed_quantities: set[int] = {expected_qty}
            for fb_m in re.finditer(
                r"\b(?:fall\s+back\s+to|otherwise(?:\s+just|\s+add)?|or\s+just|drop\s+to)\s+"
                r"(\d+|one|a|an|two|three|four|five|six|seven|eight|nine|ten)\b"
                r"|\b\d+\s+or\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
                low,
            ):
                fb_raw = fb_m.group(1) or fb_m.group(2)
                fb_val = int(fb_raw) if fb_raw.isdigit() else _WORD_NUMBERS.get(fb_raw)
                if fb_val is not None:
                    allowed_quantities.add(fb_val)
            # In "Add 6 portions or dish D9999", only a truly bare alternative permits qty 1.
            if (
                arg_dish_id
                and len(or_alternatives) > 1
                and any(
                    arg_dish_id.lower() in seg
                    and not re.search(
                        r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", seg
                    )
                    for seg in or_alternatives[1:]
                )
            ):
                allowed_quantities.add(1)
            if allowed_quantities and proposed_qty not in allowed_quantities:
                return (
                    False,
                    f"Requested quantity {expected_qty} does not match proposed {proposed_qty}.",
                )
        elif mode == "set":
            return (
                False,
                "Could not determine the exact quantity for this update; please specify it.",
            )
        elif mode == "increment" and proposed_qty > 1:
            return (
                False,
                f"Refusing to add {proposed_qty} portions when no quantity greater than 1 was "
                "requested.",
            )

    return True, None


# ---------------------------------------------------------------------------
# Unambiguous option structuring, display context & reference resolution
# ---------------------------------------------------------------------------


def build_presented_options(search_payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten MCP search_restaurants payload into unambiguous restaurant+dish option records.

    Explicitly separates restaurant_rating vs dish_rating and preserves duplicate dish names
    with distinct restaurant_id and dish_id (Issues B & C fixes).
    """
    options: list[dict[str, Any]] = []
    for rest in search_payload.get("restaurants") or []:
        rest_id = str(rest.get("id") or "")
        rest_name = str(rest.get("name") or "")
        rest_rating = str(rest.get("rating") or "")
        is_open = bool(rest.get("is_open", False))
        cuisine = str(rest.get("cuisine") or "")
        for dish in rest.get("matching_dishes") or []:
            options.append(
                {
                    "index": len(options) + 1,
                    "restaurant_id": rest_id,
                    "restaurant_name": rest_name,
                    "restaurant_rating": rest_rating,
                    "cuisine": cuisine,
                    "is_open": is_open,
                    "dish_id": str(dish.get("id") or ""),
                    "dish_name": str(dish.get("name") or ""),
                    "dish_rating": str(dish.get("rating") or ""),
                    "price": str(dish.get("price") or ""),
                    "estimated_total": str(dish.get("estimated_total") or dish.get("price") or ""),
                    "eta_minutes": dish.get("eta_minutes", rest.get("eta_minutes")),
                    "spice_level": dish.get("spice_level"),
                    "veg_type": str(dish.get("veg_type") or ""),
                    "jain_friendly": bool(dish.get("jain_friendly", False)),
                    "allergens": list(dish.get("allergens") or []),
                }
            )
    return options


def build_llm_safe_search_view(search_payload: dict[str, Any]) -> dict[str, Any]:
    """Provide unambiguous field names to Gemini so dish/restaurant ratings never collide."""
    options = build_presented_options(search_payload)
    return {
        "city": search_payload.get("city"),
        "used_city_fallback": search_payload.get("used_city_fallback"),
        "effective_budget": search_payload.get("effective_budget"),
        "total_matching_restaurants": search_payload.get("total"),
        "total_options_shown": len(options),
        "options": options,
        "note": search_payload.get("note"),
    }


def render_options_deterministically(options: list[dict[str, Any]], *, max_items: int = 10) -> str:
    """Render authoritative factual recommendation lines directly from MCP output."""
    if not options:
        return "No open options matched all of your active constraints."
    shown = options[:max_items]
    lines = [
        f"Found {len(options)} matching option(s)"
        + (f" (showing first {len(shown)}):" if len(options) > len(shown) else ":")
    ]
    for opt in shown:
        allergens = ", ".join(opt["allergens"]) if opt["allergens"] else "none"
        lines.append(
            f"{opt['index']}. {opt['dish_name']} [{opt['dish_id']}] — "
            f"{opt['restaurant_name']} [{opt['restaurant_id']}] "
            f"(Restaurant rating: {opt['restaurant_rating']}/5, "
            f"Dish rating: {opt['dish_rating']}/5)"
            f" | ₹{opt['estimated_total']} | Spice: {opt['spice_level']}/5 | "
            f"ETA: {opt['eta_minutes']} min | Allergens: {allergens}"
        )
    return "\n".join(lines)


def resolve_option_reference(
    text: str,
    options: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Resolve user references like 'the first one', 'cheaper', 'fastest', 'from Sweet Corner'."""
    if not options:
        return None, []
    low = (text or "").strip().lower()

    # Exact dish_id / restaurant_id reference takes highest priority.
    dish_id_m = re.search(r"\b(d\d{4})\b", low)
    if dish_id_m:
        did = dish_id_m.group(1).upper()
        matches = [o for o in options if o.get("dish_id") == did]
        return (matches[0], matches) if len(matches) == 1 else (None, matches)

    # Ordinal references ("the first one", "2nd").
    for word, idx in _ORDINALS.items():
        if re.search(rf"\b(?:the\s+)?{re.escape(word)}(?:\s+one|\s+option|\s+dish)?\b", low):
            if idx < len(options):
                return options[idx], [options[idx]]
            return None, []

    # Superlative references ("the cheaper/cheapest one", "the fastest one").
    if re.search(r"\b(?:cheaper|cheapest|lowest\s+price)\b", low):
        ranked = sorted(
            options,
            key=lambda o: (
                _parse_decimal_safe(str(o.get("estimated_total") or "999999")) or Decimal("999999")
            ),
        )
        return ranked[0], [ranked[0]]
    if re.search(r"\b(?:faster|fastest|quickest)\b", low):
        ranked = sorted(options, key=lambda o: int(o.get("eta_minutes") or 999999))
        return ranked[0], [ranked[0]]

    # Restaurant name substring ("the one from Sweet Corner").
    from_m = re.search(r"\bfrom\s+([a-z0-9\s]+?)(?:[.,!?]|$)", low)
    if from_m:
        target = from_m.group(1).strip()
        matches = [o for o in options if target in str(o.get("restaurant_name") or "").lower()]
        if len(matches) == 1:
            return matches[0], matches
        if len(matches) > 1:
            return None, matches

    # Dish keyword match ("that dosa", "the paneer", "the biryani").
    dish_kw_m = re.search(
        r"\b(?:that|the|add\s+(?:the)?|swap\s+(?:the)?|remove\s+(?:the)?)\s+([a-z][a-z\s]{2,30})\b",
        low,
    )
    if dish_kw_m:
        raw_kw = re.sub(
            r"\b(?:one|dish|option|please|two|portions?)\b", "", dish_kw_m.group(1)
        ).strip()
        if raw_kw and raw_kw not in {"order", "cart", "food", "restaurant", "spicy"}:
            matches = [o for o in options if raw_kw in str(o.get("dish_name") or "").lower()]
            if len(matches) == 1:
                return matches[0], matches
            if len(matches) > 1:
                return None, matches

    return None, []
