"""Deterministic fallback city coordinates for profiles omitting street coordinates."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple


class CityCoordinate(NamedTuple):
    """WGS-84 latitude/longitude coordinate pair."""

    lat: float
    lng: float


# Mean restaurant coordinates per city rounded to 4 decimals from data/twiggy_genie_v1/
# restaurants.json (20 restaurants per city). Wrapped in MappingProxyType to prevent mutation.
CITY_FALLBACK_COORDINATES: Mapping[str, CityCoordinate] = MappingProxyType(
    {
        "Bengaluru": CityCoordinate(lat=12.9680, lng=77.5871),
        "Chennai": CityCoordinate(lat=13.0689, lng=80.2747),
        "Delhi": CityCoordinate(lat=28.6225, lng=77.2146),
        "Hyderabad": CityCoordinate(lat=17.3892, lng=78.4804),
        "Mumbai": CityCoordinate(lat=19.0590, lng=72.8782),
        "Pune": CityCoordinate(lat=18.5116, lng=73.8745),
    }
)

_CITY_LOOKUP: Mapping[str, tuple[str, CityCoordinate]] = MappingProxyType(
    {name.lower(): (name, coord) for name, coord in CITY_FALLBACK_COORDINATES.items()}
)


def get_city_fallback_coordinates(city: str) -> CityCoordinate:
    """Return deterministic fallback coordinates for a supported city.

    Raises ValueError for empty or unsupported cities instead of silently substituting another city.
    """
    normalized = (city or "").strip().lower()
    entry = _CITY_LOOKUP.get(normalized)
    if entry is None:
        supported = ", ".join(CITY_FALLBACK_COORDINATES)
        raise ValueError(f"Unsupported city '{city}'. Supported cities: {supported}.")
    return entry[1]


def resolve_coordinates(
    city: str,
    lat: float | None = None,
    lng: float | None = None,
) -> tuple[CityCoordinate, bool]:
    """Resolve user coordinates, returning (coordinate, used_fallback).

    Requires lat and lng to be supplied together when provided, within WGS-84 bounds.
    """
    if (lat is None) != (lng is None):
        raise ValueError("Latitude and longitude must both be provided or both omitted.")

    if lat is not None and lng is not None:
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lng <= 180.0):
            raise ValueError("Coordinates are outside valid latitude/longitude bounds.")
        return CityCoordinate(lat=lat, lng=lng), False

    return get_city_fallback_coordinates(city), True
