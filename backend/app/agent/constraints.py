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
    conflicts: list[str] = field(default_factory=list)


def extract_constraints(text: str) -> ExtractedConstraints:
    """Extract normalized dietary, allergen, budget, ETA, spice, and city constraints."""
    out = ExtractedConstraints()
    low = (text or "").strip().lower()
    if not low:
        return out

    # City matching (exact supported list).
    for city in _SUPPORTED_CITIES:
        if re.search(rf"\b{re.escape(city.lower())}\b", low):
            out.city = city
            break

    # Diet extraction: exclude negated mentions (e.g. "no non-veg") before matching affirmative.
    diet_scan = re.sub(
        r"\b(?:no|not|without|avoid|exclude|skip|never)\s+"
        r"(?:non[\s-]*veg(?:etarian)?|veg(?:etarian)?|jain|eggetarian)\b",
        " ",
        low,
    )
    if re.search(r"\bjain\b", diet_scan):
        out.diet = "jain"
    elif re.search(r"\beggetarian\b", diet_scan):
        out.diet = "eggetarian"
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

    # Budget extraction using exact Decimal semantics (never misparse ETA/distance units!).
    _non_money_unit = (
        r"(?!\s*(?:min(?:ute)?s?|hrs?|hours?|secs?|seconds?|km|dishes?|items?|portions?))"
    )
    strict_m = re.search(
        rf"\b(?:under|below|less\s+than)\s*(?:₹|rs\.?|inr)?\s*"
        rf"([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}",
        low,
    )
    update_budget_m = re.search(
        rf"\b(?:raise|increase|change|update|set|bump)(?:\s+(?:my|the|it))?"
        rf"(?:\s+budget)?\s+to\s+(?:₹|rs\.?|inr)?\s*"
        rf"([\d,]+(?:\.\d{{1,2}})?)\b{_non_money_unit}",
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
                out.budget = parsed - Decimal("0.01")
                out.budget_strict_under = True
                if re.search(r"\b(?:actually|instead|keep\s+it|change)\b", low):
                    out.explicit_budget_change = True
    elif update_budget_m:
        parsed = _parse_decimal_safe(update_budget_m.group(1))
        if parsed is not None:
            out.budget = parsed
            out.budget_strict_under = False
            out.explicit_budget_change = True
    elif incl_m:
        parsed = _parse_decimal_safe(incl_m.group(1))
        if parsed is not None:
            out.budget = parsed
            out.budget_strict_under = False
            if re.search(r"\b(?:actually|budget\s+is)\b", low):
                out.explicit_budget_change = True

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

    # Qualitative spice vocabulary with strict negation-first handling.
    if num_min_m is None and num_max_m is None and num_eq_m is None:
        if re.search(
            r"\b(?:not\s+(?:too\s+)?spicy|non[\s-]*spicy|no\s+spice|spice[\s-]*free)\b", low
        ):
            out.max_spice_level = 1
        elif re.search(r"\bless\s+spicy\b", low):
            out.less_spicy_relative = True
            out.max_spice_level = 2
        elif re.search(r"\bmild(?:ly\s+spicy)?\b", low):
            out.max_spice_level = 2
        elif re.search(r"\b(?:medium\s+spicy?|moderately\s+spicy)\b", low):
            out.min_spice_level = 2
            out.max_spice_level = 3
        elif re.search(r"\b(?:very|extra|super|extremely)\s+spicy\b", low):
            out.min_spice_level = 5
        elif re.search(r"\bspicy\b", low):
            # Issue A fix: generic benchmark interpretation of "spicy" is >= 4.
            out.min_spice_level = 4

    # Explicit conflict detection on spice bounds.
    if (
        out.min_spice_level is not None
        and out.max_spice_level is not None
        and out.min_spice_level > out.max_spice_level
    ):
        out.conflicts.append("Minimum spice level exceeds maximum spice level.")

    # Quantity phrases (e.g., "make it two", "add 2 portions").
    qty_m = re.search(
        r"\b(?:make\s+it|add|want|order|set\s+(?:quantity\s+)?to|quantity)\s+"
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
        low,
    )
    if qty_m:
        raw_q = qty_m.group(1)
        out.quantity = int(raw_q) if raw_q.isdigit() else _WORD_NUMBERS.get(raw_q)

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
        merged["diet"] = delta.diet
    if delta.exclude_allergens:
        prev = list(merged.get("exclude_allergens") or [])
        for code in delta.exclude_allergens:
            if code not in prev:
                prev.append(code)
        merged["exclude_allergens"] = prev
    if delta.budget is not None:
        effective = (
            min(delta.budget, profile_budget) if profile_budget is not None else delta.budget
        )
        merged["budget"] = _money_str(effective)
        merged["budget_strict_under"] = delta.budget_strict_under
    elif profile_budget is not None and "budget" not in merged:
        merged["budget"] = _money_str(profile_budget)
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
    allow_constraint_change: bool = False,
    user_budget: Decimal | None = None,
) -> dict[str, Any]:
    """Enforce active constraints across search_restaurants, get_menu, add_to_cart & preview_order.

    Model-generated arguments can tighten restrictions but never relax active budget, ETA, diet,
    allergen exclusions, city, or open_only. Raises ValueError on malformed numeric arguments.
    """
    out = dict(tool_args or {})
    if is_search:
        out["open_only"] = True
        if active.get("city"):
            out["city"] = active["city"]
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
    cap_source = user_budget if (allow_constraint_change and user_budget is not None) else None
    if cap_source is not None:
        model_cap = (
            _parse_decimal_safe(str(out["budget"])) if out.get("budget") is not None else None
        )
        effective = min(cap_source, model_cap) if model_cap is not None else cap_source
        out["budget"] = _money_str(effective)
    elif active.get("budget") is not None:
        active_cap = _parse_decimal_safe(str(active["budget"]))
        if active_cap is not None:
            model_cap = (
                _parse_decimal_safe(str(out["budget"])) if out.get("budget") is not None else None
            )
            effective = min(active_cap, model_cap) if model_cap is not None else active_cap
            out["budget"] = _money_str(effective)

    # ETA: validate unconditionally and tighten with active deadline.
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
    cleaned = (text or "").strip()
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
    low = (text or "").strip().lower()
    if re.search(
        r"\b(?:add|put|cart|order|checkout|place|buy|remove|delete|drop|swap|replace|"
        r"make\s+it|cancel|clear)\b",
        low,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:find|search|show|suggest|recommend|browse|looking\s+for|anything|"
            r"options?|menu|hungry|under|spicy|veg|jain|cheaper|faster)\b",
            low,
        )
    )


def is_preview_only_intent(text: str) -> bool:
    """True when the user asked only to preview/checkout without mutating cart items."""
    low = (text or "").strip().lower()
    if re.search(
        r"\b(?:add|put|remove|delete|drop|swap|replace|change|make\s+it|clear|empty|cancel)\b",
        low,
    ):
        return False
    return is_checkout_intent(low)


def is_checkout_intent(text: str) -> bool:
    low = (text or "").strip().lower()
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
    low = (text or "").strip().lower()
    return bool(
        re.match(
            r"^(?:what(?:'s|\s+is)\s+in\s+my\s+cart|show(?:\s+me)?\s+my\s+cart|view\s+cart|"
            r"my\s+cart|check\s+cart)[\s.?!]*$",
            low,
        )
    )


def is_track_intent(text: str) -> bool:
    low = (text or "").strip().lower()
    return bool(
        re.search(
            r"\b(?:where\s+is\s+my\s+(?:food|order)|track(?:\s+my)?\s+order|order\s+status|"
            r"status\s+of\s+my\s+order)\b",
            low,
        )
    )


_CLAUSE_NEGATION_RE = re.compile(
    r"\b(?:don'?t|do\s+not|never|not|without|skip|keep|avoid|can\s+i|could\s+i|should\s+i)\b",
    re.IGNORECASE,
)
_UNCERTAINTY_OR_CONDITION_RE = re.compile(
    r"\b(?:maybe|perhaps|might|probably|possibly|unsure|not\s+sure|thinking\s+about|"
    r"wonder(?:ing)?|if|unless|in\s+case|suppose)\b",
    re.IGNORECASE,
)


def _clause_is_affirmative(text: str, action_pattern: str) -> bool:
    """True only when an unambiguous, unconditional clause asserts action_pattern."""
    cleaned = (text or "").strip()
    if not cleaned or "?" in cleaned or _UNCERTAINTY_OR_CONDITION_RE.search(cleaned):
        return False
    for clause in re.split(r"[.!;,]+|\bbut\b", cleaned, flags=re.IGNORECASE):
        c = clause.strip()
        if not c or not re.search(action_pattern, c, re.IGNORECASE):
            continue
        return not _CLAUSE_NEGATION_RE.search(c)
    return False


def is_cancel_order_intent(text: str) -> bool:
    return _clause_is_affirmative(
        text, r"\bcancel\s+(?:my\s+|the\s+|this\s+|that\s+)?order\b|\bcancel\s+it\b"
    )


def is_cancellation_authorized(text: str) -> bool:
    """True strictly when an affirmative non-question user clause authorizes cancellation."""
    return is_cancel_order_intent(text)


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
    r"\b(?:(?:raise|increase|change|update|set|bump)(?:\s+(?:my|the|it))?\s*(?:budget)?\s+to|"
    r"actually\s+(?:my\s+)?budget|reset\s+(?:order\s+)?constraints?)\b",
    re.IGNORECASE,
)
_PREVIEW_PHRASE_RE = re.compile(
    r"\b(?:preview|checkout|check\s+out|order\s+preview|show\s+(?:me\s+)?(?:the\s+|my\s+)?"
    r"(?:order\s+)?(?:preview|total|cost)|total\s+cost|tell\s+me\s+the\s+cost|"
    r"before\s+(?:ordering|placing)|ready\s+to\s+order|confirm\s+order)\b",
    re.IGNORECASE,
)


def classify_turn_permissions(text: str) -> TurnPermissions:
    """Default-deny write authorization: a model proposal alone never authorizes a mutation."""
    cleaned = (text or "").strip()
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
    is_search_only = is_search_only_intent(cleaned) and not allow_cart and not allow_cancel
    return TurnPermissions(
        allow_cart_mutation=allow_cart,
        allow_constraint_change=allow_constraints,
        allow_preview=has_preview_phrase or allow_cart,
        allow_cancel=allow_cancel,
        is_preview_request=has_preview_phrase and not allow_cart,
        is_search_only=is_search_only,
    )


def parse_remove_target(text: str) -> tuple[Literal["dish_id", "pronoun", "name"], str | None]:
    """Parse a deterministic removal request strictly without unrelated sole-item fallbacks."""
    low = (text or "").strip().lower()
    did_m = re.search(r"\b(d\d{4})\b", low)
    if did_m:
        return "dish_id", did_m.group(1).upper()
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
    low = (text or "").strip().lower()
    m = re.match(
        r"^(?:actually\s+)?(?:make\s+it|set\s+it\s+to)\s+"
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
        r"\b(?:remove\s+(?:that|it|the\s+\w+)|delete\s+(?:that|it))\b",
    )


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
