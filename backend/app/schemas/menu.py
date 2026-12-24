"""Typed restaurant menu and compatibility results."""

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.auth import AllergenCode, DietType
from app.schemas.search import Money

RestaurantId = Annotated[str, Field(pattern=r"^R[0-9]{3}$")]
DishId = Annotated[str, Field(pattern=r"^D[0-9]{4}$")]


class Restrictions(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    budget: Money | None = Field(None, description="Additional inclusive INR cap for this call.")
    diet: DietType | None = Field(
        None, description="Optional stricter diet, intersected with profile."
    )
    exclude_allergens: list[AllergenCode] = Field(
        default_factory=list,
        max_length=7,
        description="Additional exclusions. Profile exclusions always apply.",
    )


class MenuInput(Restrictions):
    restaurant_id: RestaurantId = Field(description="Original restaurant ID from search.")
    query: str | None = Field(
        None, min_length=1, max_length=100, description="Dish name substring."
    )
    max_price: Money | None = Field(None, description="Inclusive maximum price of one portion.")
    veg_only: bool = False
    compatible_only: bool = Field(
        False, description="Only available, compatible one-portion choices."
    )
    limit: int = Field(25, ge=1, le=25)
    offset: int = Field(0, ge=0, le=10000)

    @field_validator("query")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("Use printable search text.")
        return value


class MenuRestaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: Decimal
    is_open: bool
    open_hours: str
    eta_minutes: int | None
    blocked_reasons: list[str]


class MenuItem(BaseModel):
    dish_id: str
    name: str
    price: Decimal
    rating: Decimal
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    eta_minutes: int | None
    compatible_with_profile: bool
    blocked_reasons: list[str]


class MenuResult(BaseModel):
    restaurant: MenuRestaurant
    items: list[MenuItem]
    total: int
    limit: int
    offset: int
    has_more: bool
    effective_budget: Decimal | None
    uses_city_fallback: bool
