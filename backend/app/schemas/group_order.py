"""Public group projections contain catalogue data and anonymous membership slots."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.menu import DishId


class GroupVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True, le=2_147_483_646)


class GroupQuantity(GroupVersion):
    quantity: int = Field(ge=0, le=50, strict=True)


class GroupInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invitation: str = Field(
        pattern=r"^[A-Za-z0-9_-]{43}$", min_length=43, max_length=43, repr=False
    )


class GroupSummary(BaseModel):
    id: UUID
    restaurant_name: str
    is_host: bool
    expires_at: datetime
    status: Literal["open", "expired", "imported"]
    invitation_revoked: bool
    version: int


class GroupLine(BaseModel):
    dish_id: DishId
    name: str
    quantity: int
    unit_price: Decimal
    subtotal: Decimal


class Contribution(BaseModel):
    slot: int
    items: list[GroupLine]
    subtotal: Decimal


class GroupView(GroupSummary):
    restaurant_id: str
    my_slot: int
    contributions: list[Contribution]
    total: Decimal


class CreatedGroup(BaseModel):
    group: GroupView
    invitation: str = Field(repr=False)


class GroupMenuLine(BaseModel):
    dish_id: DishId
    name: str
    price: Decimal
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    blocked_reasons: list[str]
