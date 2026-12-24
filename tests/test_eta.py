from decimal import Decimal

import pytest

from app.core.locations import CITY_FALLBACK_COORDINATES, CityCoordinate
from app.services.eta import (
    DeliverySettings,
    delivery,
    delivery_minutes,
    destination,
    eta_minutes,
    road_km,
)

ORIGIN = CityCoordinate(0, 0)


def test_distance_and_rounding(monkeypatch):
    monkeypatch.setattr(delivery, "delivery_road_factor", 1.3)
    assert road_km(ORIGIN, ORIGIN) == 0
    assert road_km(ORIGIN, CityCoordinate(0, 1)) == pytest.approx(111.195 * 1.3, abs=0.001)
    assert delivery_minutes(0, 25) == 0
    assert eta_minutes(12, delivery_minutes(0, 25)) == 12
    assert delivery_minutes(5, 25) == 12
    assert delivery_minutes(5.001, 25) == 13
    assert delivery_minutes(5, 50) == 6
    assert delivery_minutes(0.00001, 25) == 1
    assert eta_minutes(10, 5) == 15
    assert eta_minutes(12, 5, 2) == 19
    assert eta_minutes(12, 5, 40) == 37


def test_configuration_applies_to_travel(monkeypatch):
    monkeypatch.setenv("DELIVERY_ROAD_FACTOR", "1.5")
    monkeypatch.setenv("DELIVERY_SPEED_KMH", "30")
    monkeypatch.setattr("app.services.eta.delivery", DeliverySettings())
    distance = road_km(ORIGIN, CityCoordinate(0, 1))
    assert distance == pytest.approx(111.195 * 1.5, abs=0.001)
    assert delivery_minutes(distance) == 334


@pytest.mark.parametrize("invalid", [-1, float("inf"), float("nan")])
def test_invalid_distance_or_factor(invalid):
    with pytest.raises(ValueError):
        delivery_minutes(invalid, 25)
    with pytest.raises(ValueError):
        DeliverySettings(delivery_road_factor=invalid)


@pytest.mark.parametrize("city", CITY_FALLBACK_COORDINATES)
def test_profile_coordinates(city):
    assert destination(city, None, None) == (CITY_FALLBACK_COORDINATES[city], True)
    assert destination(city, Decimal("0"), Decimal("1")) == (CityCoordinate(0, 1), False)


@pytest.mark.parametrize("speed", [0, -1, float("nan"), float("inf")])
def test_invalid_speed(speed):
    with pytest.raises(ValueError):
        delivery_minutes(10, speed)
    with pytest.raises(ValueError):
        DeliverySettings(delivery_speed_kmh=speed)


@pytest.mark.parametrize("lat,lng", [(91, 0), (0, -181), (None, 1), (float("nan"), 0)])
def test_invalid_coordinate(lat, lng):
    with pytest.raises(ValueError):
        destination("Mumbai", lat, lng)
    if lat is not None:
        with pytest.raises(ValueError):
            road_km(ORIGIN, CityCoordinate(lat, lng))
