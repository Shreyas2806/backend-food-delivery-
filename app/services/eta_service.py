import math
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.models.order import OrderStatus
from app.schemas.location import RiderLocationRequest
from app.schemas.tracking import LocationSample, TrackingSnapshot
from app.services.geo_service import haversine_km


def calculate_haversine_distance(lat1, lng1, lat2, lng2) -> float | None:
    for lat, lng in ((lat1, lng1), (lat2, lng2)):
        if not all(type(v) in (float, int) for v in (lat, lng)):
            return None
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return None
    return haversine_km(lat1, lng1, lat2, lng2)


def freshness_seconds() -> float:
    return min(settings.eta_max_location_age_seconds, settings.rider_location_ttl_seconds)


def fresh(sample: LocationSample | None, now: datetime) -> bool:
    return sample is not None and 0 <= (now - sample.timestamp).total_seconds() < freshness_seconds()


def _speed(value):
    if not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
        return settings.eta_default_speed_kmph
    return max(settings.eta_min_speed_kmph, min(settings.eta_max_speed_kmph, value))


def calculate_smoothed_speed(previous, measured):
    if not isinstance(measured, (float, int)) or not 0 < measured <= settings.eta_max_speed_kmph:
        return _speed(previous)
    alpha = settings.eta_smoothing_factor
    return _speed(alpha * measured + (1 - alpha) * _speed(previous))


def movement_speed(before, after, prior_speed):
    if not before or before.rider_id != after.rider_id:
        return settings.eta_default_speed_kmph
    dt = (after.timestamp - before.timestamp).total_seconds()
    if dt >= freshness_seconds():
        return settings.eta_default_speed_kmph
    if dt < 1:
        return _speed(prior_speed)
    km = haversine_km(before.lat, before.lng, after.lat, after.lng)
    # Ignore sub-five-metre jitter. Reject jumps rather than clipping them to a fast trip.
    if km < .005:
        if dt >= settings.rider_location_update_interval_seconds * .9:
            return calculate_smoothed_speed(prior_speed, settings.eta_min_speed_kmph)
        return _speed(prior_speed)
    return calculate_smoothed_speed(prior_speed, km * 3600 / dt)


def calculate_remaining_distance(status, point, pickup, destination):
    if status == OrderStatus.DELIVERED:
        return 0.0
    if not point or not destination or status not in (OrderStatus.READY, OrderStatus.PICKED_UP):
        return None
    if status == OrderStatus.READY and not pickup:
        return None
    path = [point, pickup, destination] if status == OrderStatus.READY else [point, destination]
    legs = [calculate_haversine_distance(*a, *b) for a, b in zip(path, path[1:])]
    if None in legs:
        return None
    return sum(legs) * settings.eta_road_distance_factor


def calculate_eta_minutes(distance_km, speed_kmph=None, *, pickup=False):
    if distance_km is None or not math.isfinite(distance_km) or distance_km < 0:
        return None
    buffer = settings.eta_pickup_buffer_minutes if pickup else 0
    return math.ceil(distance_km * 60 / _speed(speed_kmph) + buffer)


def calculate_tracking_eta(order, sample=None, speed=None, last_seen=None, unavailable=False, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    status = order.status
    trackable = order.rider_id and status in (OrderStatus.READY, OrderStatus.PICKED_UP)
    stage = "SEARCHING_FOR_RIDER" if status == OrderStatus.READY and not order.rider_id else status.value
    result = TrackingSnapshot(order_id=order.id, status=status, rider_id=order.rider_id,
                              tracking_stage=stage, timestamp=now)
    if status == OrderStatus.DELIVERED:
        result.distance_km = result.eta_minutes = 0
    if not trackable:
        return result
    if unavailable:
        result.message = "Live location temporarily unavailable"
        return result
    result.last_location_at = last_seen
    result.is_rider_online = False
    if not fresh(sample, now) or sample.rider_id != order.rider_id:
        return result
    result.is_rider_online = True
    result.last_location_at = sample.timestamp
    result.location = RiderLocationRequest(lat=sample.lat, lng=sample.lng)
    distance = calculate_remaining_distance(status, (sample.lat, sample.lng), order.pickup, order.destination)
    if getattr(order, "stops", ()):
        path = ((sample.lat, sample.lng), *order.stops)
        legs = [calculate_haversine_distance(*p, *q) for p, q in zip(path, path[1:])]
        distance = None if None in legs else sum(legs) * settings.eta_road_distance_factor
    if distance is not None:
        result.distance_km = round(distance, 3)
        result.eta_minutes = calculate_eta_minutes(distance, speed, pickup=status == OrderStatus.READY)
        result.estimated_arrival_at = now + timedelta(minutes=result.eta_minutes)
    return result
