"""Simulated ETA in whole minutes, including preparation and road travel."""

import math
from collections.abc import Iterable
from decimal import Decimal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ROOT_ENV_FILE
from app.core.locations import CityCoordinate, resolve_coordinates


class DeliverySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )
    delivery_speed_kmh: float = Field(25, gt=0, allow_inf_nan=False)
    delivery_road_factor: float = Field(1.3, ge=1, allow_inf_nan=False)


delivery = DeliverySettings()


def road_km(start: CityCoordinate, end: CityCoordinate) -> float:
    for point in (start, end):
        if not (-90 <= point.lat <= 90 and -180 <= point.lng <= 180):
            raise ValueError("Invalid coordinates")
    lat1, lat2 = map(math.radians, (start.lat, end.lat))
    dlon = math.radians(end.lng - start.lng)
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    geographical_km = 6371 * 2 * math.asin(math.sqrt(min(1.0, a)))
    return geographical_km * delivery.delivery_road_factor


def destination(city: str, lat: Decimal | None, lng: Decimal | None) -> tuple[CityCoordinate, bool]:
    return resolve_coordinates(
        city, float(lat) if lat is not None else None, float(lng) if lng is not None else None
    )


def delivery_minutes(distance_km: float, speed_kmh: float | None = None) -> int:
    if speed_kmh is None:
        speed_kmh = delivery.delivery_speed_kmh
    if not math.isfinite(speed_kmh) or speed_kmh <= 0:
        raise ValueError("Invalid delivery speed")
    if not math.isfinite(distance_km) or distance_km < 0:
        raise ValueError("Invalid distance")
    return math.ceil(Decimal(str(distance_km)) * 60 / Decimal(str(speed_kmh)))


def eta_minutes(prep_minutes: int, travel_minutes: int, quantity: int = 1) -> int:
    if prep_minutes <= 0 or quantity < 1 or travel_minutes < 0:
        raise ValueError("Invalid preparation, travel or quantity")
    return prep_minutes + min(20, 2 * (quantity - 1)) + travel_minutes


def cart_eta_minutes(items: Iterable[tuple[int, int]], travel_minutes: int) -> int:
    """Parallel preparation, a single batch adjustment and a single journey."""
    longest = portions = 0
    for prep, qty in items:
        if type(qty) is not int or qty < 1 or prep < 1:
            raise ValueError("Expected positive preparation and portion count.")
        longest = max(longest, prep)
        portions += qty
    return eta_minutes(longest, travel_minutes, portions)
