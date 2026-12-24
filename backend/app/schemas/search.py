"""Shared REST query parameters and MCP JSON schemas."""

from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.auth import AllergenCode, DietType

Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
Rating = Annotated[Decimal, Field(ge=0, le=5)]
Spice = Annotated[int, Field(ge=0, le=5)]


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    query: str | None = Field(
        None,
        min_length=1,
        max_length=100,
        description="Literal substring of restaurant or dish name, ignoring case.",
    )
    city: str | None = Field(
        None,
        min_length=1,
        max_length=64,
        description="Exact city. Defaults to the delivery profile city.",
    )
    cuisine: str | None = Field(
        None, min_length=1, max_length=64, description="Exact cuisine, ignoring case."
    )
    veg_only: bool = Field(False, description="Further restrict results to vegetarian dishes.")
    diet: DietType | None = Field(None, description="Additional diet. Cannot relax profile rules.")
    exclude_allergens: list[AllergenCode] = Field(
        default_factory=list,
        max_length=7,
        description="Additional excluded catalogue tags, combined with profile exclusions.",
    )
    min_price: Money | None = Field(None, description="Minimum unit dish price in INR.")
    max_price: Money | None = Field(None, description="Maximum unit dish price in INR.")
    budget: Money | None = Field(
        None,
        description="Inclusive all-in INR cap, also limited by profile. For 'under' deduct ₹0.01.",
    )
    quantity: int = Field(
        1, ge=1, le=50, description="Portions of one matching dish for total and ETA."
    )
    min_rating: Rating | None = Field(None, description="Minimum restaurant rating out of 5.")
    min_dish_rating: Rating | None = Field(None, description="Minimum dish rating out of 5.")
    min_spice_level: Spice | None = Field(None, description="Inclusive minimum spice level.")
    max_spice_level: Spice | None = Field(None, description="Inclusive maximum spice level.")
    max_eta_minutes: int | None = Field(
        None,
        ge=1,
        le=1440,
        description="Inclusive maximum minutes for preparation plus road travel.",
    )
    open_only: bool = Field(
        False, description="Only currently open restaurants. Closed entries are browse-only."
    )
    limit: int = Field(10, ge=1, le=20, description="Restaurants per page.")
    offset: int = Field(0, ge=0, le=10000, description="Number of matching restaurants to skip.")

    @field_validator("query", "city", "cuisine")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("Use printable search text.")
        return value

    @field_validator("exclude_allergens", mode="before")
    @classmethod
    def normalize_codes(cls, values: object) -> object:
        if isinstance(values, list):
            return [v.strip().lower() if isinstance(v, str) else v for v in values]
        return values

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price exceeds max_price")
        if (
            self.min_spice_level is not None
            and self.max_spice_level is not None
            and self.min_spice_level > self.max_spice_level
        ):
            raise ValueError("min_spice_level exceeds max_spice_level")
        return self


class DishMatch(BaseModel):
    id: str
    name: str
    price: Decimal
    rating: Decimal
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    eta_minutes: int
    estimated_total: Decimal = Field(description="All-inclusive unit price times quantity in INR.")


class RestaurantMatch(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: Decimal
    is_open: bool
    eta_minutes: int
    delivery_fee: Decimal = Field(description="Always 0.00. Simulated prices include delivery.")
    matching_dish_count: int
    matching_dishes: list[DishMatch]


class SearchResult(BaseModel):
    restaurants: list[RestaurantMatch]
    city: str
    used_city_fallback: bool
    effective_budget: Decimal | None
    quantity: int
    total: int
    limit: int
    offset: int
    has_more: bool
    note: str | None
