"""Typed request and response schemas for authentication, profiles, and eval tokens."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.locations import get_city_fallback_coordinates

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]
AllergenCode = Literal["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"]


def _normalize_city(value: str) -> str:
    cleaned = value.strip()
    # Validate supported city immediately and canonicalize casing via centralized mapping.
    get_city_fallback_coordinates(cleaned)
    for canonical in ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"):
        if canonical.lower() == cleaned.lower():
            return canonical
    raise ValueError(f"Unsupported city '{value}'.")


def _check_paired_coords(
    lat: Decimal | None,
    lng: Decimal | None,
) -> None:
    if (lat is None) != (lng is None):
        raise ValueError("Latitude and longitude must both be provided or both omitted.")
    if lat is not None and lng is not None:
        if not (Decimal("-90") <= lat <= Decimal("90")):
            raise ValueError("Latitude must be between -90 and 90.")
        if not (Decimal("-180") <= lng <= Decimal("180")):
            raise ValueError("Longitude must be between -180 and 180.")


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=8, max_length=128, repr=False)
    full_name: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    city: str = Field(min_length=1, max_length=64)
    lat: Decimal | None = None
    lng: Decimal | None = None
    diet: DietType
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=20)
    default_budget: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str) -> str:
        return _normalize_city(value)

    @model_validator(mode="after")
    def _validate_coords(self) -> SignupRequest:
        _check_paired_coords(self.lat, self.lng)
        return self


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128, repr=False)


class EvalTokenRequest(BaseModel):
    """Input accepted by the organizer-required POST /api/eval/token endpoint."""

    model_config = ConfigDict(extra="forbid")

    diet: DietType
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=20)
    city: str = Field(min_length=1, max_length=64)
    budget: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    full_name: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    lat: Decimal | None = None
    lng: Decimal | None = None

    @field_validator("allergens", mode="before")
    @classmethod
    def _normalize_allergen_strings(cls, value: object) -> object:
        if isinstance(value, list):
            return [item.strip().lower() if isinstance(item, str) else item for item in value]
        return value

    @field_validator("diet", mode="before")
    @classmethod
    def _normalize_diet_string(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str) -> str:
        return _normalize_city(value)

    @model_validator(mode="after")
    def _validate_coords(self) -> EvalTokenRequest:
        _check_paired_coords(self.lat, self.lng)
        return self


class EvalTokenResponse(BaseModel):
    """Exact organizer contract response for POST /api/eval/token."""

    token: str = Field(repr=False)


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, min_length=1, max_length=64)
    lat: Decimal | None = None
    lng: Decimal | None = None
    diet: DietType | None = None
    allergens: list[AllergenCode] | None = Field(default=None, max_length=20)
    default_budget: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str | None) -> str | None:
        return None if value is None else _normalize_city(value)

    @model_validator(mode="after")
    def _validate_coords(self) -> ProfileUpdateRequest:
        fields = self.model_fields_set
        if ("lat" in fields) != ("lng" in fields):
            raise ValueError("Latitude and longitude must both be provided or both omitted.")
        if "lat" in fields and "lng" in fields:
            _check_paired_coords(self.lat, self.lng)
        return self


class ProfileResponse(BaseModel):
    user_id: UUID
    email: str | None
    is_eval: bool
    full_name: str | None
    address: str | None
    city: str
    lat: Decimal | None
    lng: Decimal | None
    effective_lat: float
    effective_lng: float
    uses_fallback_coordinates: bool
    diet: DietType
    allergens: list[str]
    default_budget: Decimal | None


class AuthResponse(BaseModel):
    token: str = Field(repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    profile: ProfileResponse


class LogoutResponse(BaseModel):
    status: Literal["logged_out"] = "logged_out"
