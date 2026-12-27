"""Configurable bonus-feature calculations; PostgreSQL remains authoritative."""

from math import floor
from uuid import UUID

from app.core.config import settings
from app.services.geo_service import haversine_km


def geographical_zone(latitude: float, longitude: float) -> str:
    step = settings.surge_zone_grid_degrees
    lat_bucket = floor((latitude + 90.0) / step)
    lng_bucket = floor((longitude + 180.0) / step)
    return f"{lat_bucket}:{lng_bucket}"


def surge_pressure(pending_orders: int, available_capacity: int) -> float:
    return pending_orders / max(available_capacity, 1)


def surge_level(pending_orders: int, available_capacity: int) -> str:
    pressure = surge_pressure(pending_orders, available_capacity)
    if pressure >= settings.surge_critical_pressure_threshold:
        return "CRITICAL"
    if pressure >= settings.surge_high_pressure_threshold:
        return "HIGH"
    return "NORMAL"


def batch_is_feasible(
    pickup_a: tuple[float, float],
    destination_a: tuple[float, float],
    pickup_b: tuple[float, float],
    destination_b: tuple[float, float],
    *,
    same_restaurant: bool,
    added_delay_minutes: float,
) -> bool:
    pickup_proximity = haversine_km(*pickup_a, *pickup_b)
    destination_proximity = haversine_km(*destination_a, *destination_b)
    separate = haversine_km(*pickup_a, *destination_a) + haversine_km(*pickup_b, *destination_b)
    combined = haversine_km(*pickup_a, *pickup_b) + haversine_km(*pickup_b, *destination_a) + haversine_km(*destination_a, *destination_b)
    detour = max(combined - separate, 0.0)
    return (
        (same_restaurant or pickup_proximity <= settings.batching_pickup_radius_km)
        and destination_proximity <= settings.batching_destination_radius_km
        and detour <= settings.batching_max_detour_km
        and added_delay_minutes <= settings.batching_max_added_delay_minutes
    )


def batch_score(
    separate_distance_km: float,
    combined_distance_km: float,
    added_delay_minutes: float,
    waiting_minutes: float,
) -> float:
    distance_saving = separate_distance_km - combined_distance_km
    return 2.0 * distance_saving - 0.5 * added_delay_minutes - 0.1 * waiting_minutes


def surge_dispatch_score(
    rider_distance_km: float,
    waiting_minutes: float,
    pending_orders: int,
    available_capacity: int,
) -> float:
    pressure = surge_pressure(pending_orders, available_capacity)
    return (
        1.0 * waiting_minutes
        - 0.25 * rider_distance_km
        + settings.surge_priority_weight * pressure
    )
