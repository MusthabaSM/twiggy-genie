"""Cart commands, persistent order-specific constraints, and server-computed snapshots."""

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.schemas.auth import AllergenCode, DietType
from app.schemas.menu import DishId, RestaurantId, Restrictions

MAX_QUANTITY = 2_147_483_647
Quantity = Annotated[int, Field(strict=True, ge=0, le=MAX_QUANTITY)]
MaxEtaMinutes = Annotated[int, Field(strict=True, ge=1, le=1440)]


def _clean_preference_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not cleaned.isprintable():
        raise ValueError("Preferences must be printable text.")
    return cleaned


class OrderConstraints(BaseModel):
    """Persisted order-specific constraints scoped to a single user's active cart."""

    model_config = ConfigDict(extra="forbid")

    budget: Decimal | None = None
    diet: DietType | None = None
    exclude_allergens: list[AllergenCode] = Field(default_factory=list)
    max_eta_minutes: int | None = None
    preferences: str | None = None


class CartMutationInput(Restrictions):
    mode: Literal["increment", "set", "replace", "remove", "clear", "set_constraints"] = Field(
        "increment",
        description=(
            "Add by default. Set an exact count, replace a line, remove one, clear all, "
            "or update persisted order-specific constraints."
        ),
    )
    dish_id: DishId | None = Field(
        None, description="Required except clear/set_constraints. For replace, the NEW dish."
    )
    replace_dish_id: DishId | None = Field(
        None, description="OLD cart dish to remove in replace mode only."
    )
    restaurant_id: RestaurantId | None = Field(
        None, description="Optional check against the dish's shop."
    )
    quantity: Quantity | SkipJsonSchema[None] = Field(
        default_factory=lambda: None,
        description="Increment defaults to 1. Set requires a count. Zero removes. Replace defaults "
        "to the old count. Omit for remove, clear, or set_constraints.",
    )
    max_eta_minutes: MaxEtaMinutes | None = Field(
        None,
        description="Optional delivery deadline in minutes persisted for the active order.",
    )
    preferences: str | None = Field(
        None,
        max_length=250,
        description="Optional untrusted preference note persisted for the active order.",
    )
    reset_order_constraints: bool = Field(
        False,
        description=(
            "When true, replaces temporary order constraints with only the fields supplied here "
            "(profile restrictions remain strictly authoritative)."
        ),
    )

    @field_validator("quantity")
    @classmethod
    def supplied_count(cls, value: int | None) -> int:
        if value is None:
            raise ValueError("Supply an integer quantity or omit the field.")
        return value

    @field_validator("preferences")
    @classmethod
    def valid_preferences(cls, value: str | None) -> str | None:
        return _clean_preference_text(value)

    @model_validator(mode="after")
    def check_operation(self) -> Self:
        if self.mode in {"clear", "set_constraints"}:
            if any(
                x is not None
                for x in (self.dish_id, self.restaurant_id, self.quantity, self.replace_dish_id)
            ):
                raise ValueError(f"{self.mode} takes no line arguments.")
            return self
        if self.dish_id is None:
            raise ValueError("A dish_id is required.")
        if self.mode == "replace":
            if (
                not self.replace_dish_id
                or self.replace_dish_id == self.dish_id
                or self.quantity == 0
            ):
                raise ValueError("Replace needs distinct old and new dishes and positive quantity.")
        elif self.replace_dish_id is not None:
            raise ValueError("replace_dish_id is only for replace.")
        if self.mode == "remove" and self.quantity not in (None, 0):
            raise ValueError("Remove takes no positive quantity.")
        if self.mode == "set" and self.quantity is None:
            raise ValueError("Set requires quantity.")
        return self


class ViewCartInput(Restrictions):
    """No arguments needed. Optional stricter constraints are overlaid read-only."""

    max_eta_minutes: MaxEtaMinutes | None = Field(
        None,
        description="Optional delivery deadline in minutes evaluated read-only on this view.",
    )
    preferences: str | None = Field(
        None,
        max_length=250,
        description="Optional display preference text overlaid read-only on this view.",
    )

    @field_validator("preferences")
    @classmethod
    def valid_preferences(cls, value: str | None) -> str | None:
        return _clean_preference_text(value)


class CartLine(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal
    prep_minutes: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    spice_level: int
    blocked_reasons: list[str]


class CartSnapshot(BaseModel):
    cart_id: UUID | None
    version: int
    restaurant_id: str | None
    restaurant_name: str | None
    is_open: bool | None
    items: list[CartLine]
    is_empty: bool
    subtotal: Decimal
    delivery_fee: Decimal
    platform_fee: Decimal
    tax: Decimal
    total: Decimal
    effective_budget: Decimal | None
    remaining_budget: Decimal | None
    eta_minutes: int | None
    uses_city_fallback: bool
    compatible_with_profile: bool
    constraint_issues: list[str]
    order_constraints: OrderConstraints = Field(default_factory=OrderConstraints)


class CartMutationResult(BaseModel):
    changed: bool
    cart: CartSnapshot
