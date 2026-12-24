"""Intersect dietary restrictions once for catalogue queries and individual checks."""

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.sql.elements import ColumnElement

from app.models import Dish, DishAllergen

TYPES = {
    "jain": frozenset({"veg"}),
    "veg": frozenset({"veg"}),
    "eggetarian": frozenset({"egg", "veg"}),
    "nonveg": frozenset({"egg", "veg", "nonveg"}),
}


@dataclass(frozen=True, slots=True)
class DietaryPolicy:
    allowed: frozenset[str]
    jain_required: bool
    excluded: frozenset[str]

    @classmethod
    def combine(
        cls,
        profile: str,
        allergens: Iterable[str],
        *,
        diet: str | None = None,
        veg_only: bool = False,
        exclude: Iterable[str] = (),
    ) -> "DietaryPolicy":
        diets = {profile, diet or "nonveg"}
        if veg_only:
            diets.add("veg")
        allowed = TYPES[profile].intersection(*(TYPES[d] for d in diets))
        excluded = frozenset(tag.strip().lower() for tag in (*allergens, *exclude))
        return cls(allowed, "jain" in diets, excluded)

    def accepts(self, dish: Dish, allergens: Iterable[str]) -> bool:
        return (
            dish.veg_type in self.allowed
            and (not self.jain_required or dish.jain_friendly)
            and self.excluded.isdisjoint(a.strip().lower() for a in allergens)
        )

    def predicates(self) -> list[ColumnElement[bool]]:
        filters = [Dish.veg_type.in_(self.allowed)]
        if self.jain_required:
            filters.append(Dish.jain_friendly.is_(True))
        if self.excluded:
            filters.append(
                ~exists(
                    select(1).where(
                        DishAllergen.dish_id == Dish.id,
                        DishAllergen.allergen_code.in_(self.excluded),
                    )
                )
            )
        return filters
