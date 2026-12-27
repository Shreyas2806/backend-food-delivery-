import math
from uuid import UUID

import redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    InvalidCoordinatesError,
    InvalidSearchLimitError,
    InvalidSearchRadiusError,
    RedisUnavailableError,
    RestaurantNotFoundError,
    RestaurantUnavailableError,
)
from app.core.redis import rider_online_key, riders_geo_key
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.schemas.location import REDIS_GEO_MAX_LAT
from app.services.capacity_service import reserved_slots


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute approximate great-circle distance in kilometres."""
    earth_radius_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    a = min(1.0, max(0.0, a))
    return 2 * earth_radius_km * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _validate_search_params(latitude: float, longitude: float, radius_km: float, limit: int) -> None:
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        raise InvalidCoordinatesError()
    if latitude < -REDIS_GEO_MAX_LAT or latitude > REDIS_GEO_MAX_LAT or longitude < -180.0 or longitude > 180.0:
        raise InvalidCoordinatesError()
    if not math.isfinite(radius_km) or radius_km <= 0 or radius_km > settings.rider_max_search_radius_km:
        raise InvalidSearchRadiusError(
            f"Search radius must be between 0 and {settings.rider_max_search_radius_km} km"
        )
    if limit <= 0 or limit > 100:
        raise InvalidSearchLimitError("Search limit must be between 1 and 100")


def eligible_rider_rows(db: Session, candidate_ids):
    """Common account, availability and reservation filters for dispatch and monitoring."""
    return db.execute(
        select(Rider.id, Rider.capacity, Rider.active_orders, Rider.is_available, reserved_slots().label("reserved"))
        .join(User, Rider.user_id == User.id)
        .where(Rider.id.in_(candidate_ids), User.is_active.is_(True), Rider.is_available.is_(True),
               Rider.active_orders < Rider.capacity)
    ).all()


def _filter_candidates(
    db: Session,
    redis_client: redis.Redis,
    raw_candidates: list,
    excluded_set: set[UUID],
    limit: int,
) -> list[dict]:
    if not raw_candidates:
        return []

    parsed: list[tuple[UUID, float]] = []
    for member, dist in raw_candidates:
        try:
            rider_uuid = UUID(str(member))
        except ValueError:
            continue
        if rider_uuid in excluded_set:
            continue
        parsed.append((rider_uuid, float(dist)))

    if not parsed:
        return []

    try:
        online_flags = redis_client.mget([rider_online_key(rid) for rid, _ in parsed])
    except RedisError as exc:
        raise RedisUnavailableError() from exc

    online_candidates = [(rid, dist) for (rid, dist), flag in zip(parsed, online_flags) if flag is not None]
    online_candidates.sort(key=lambda pair: (pair[1], pair[0]))
    if not online_candidates:
        return []

    candidate_ids = [rid for rid, _ in online_candidates]
    rows = eligible_rider_rows(db, candidate_ids)

    eligible_by_id = {row.id: row for row in rows}
    results: list[dict] = []
    for rid, dist in online_candidates:
        row = eligible_by_id.get(rid)
        if row is None or row.active_orders + row.reserved >= row.capacity:
            continue
        results.append(
            {
                "rider_id": row.id,
                "distance_km": round(dist, 4),
                "capacity": row.capacity,
                "active_orders": row.active_orders,
                "remaining_capacity": row.capacity - row.active_orders - row.reserved,
                "is_online": True,
                "is_available": row.is_available,
            }
        )
        if len(results) >= limit:
            break
    return results


def find_nearest_available_riders(
    db: Session,
    redis_client: redis.Redis,
    latitude: float,
    longitude: float,
    radius_km: float | None = None,
    limit: int | None = None,
    excluded_rider_ids: set[UUID] | list[UUID] | None = None,
) -> list[dict]:
    resolved_radius = radius_km if radius_km is not None else settings.rider_search_radius_km
    resolved_limit = limit if limit is not None else settings.rider_search_limit
    _validate_search_params(latitude, longitude, resolved_radius, resolved_limit)

    excluded_set = set(excluded_rider_ids or ())
    initial_count = max(resolved_limit * 4, 50)

    try:
        raw_candidates = redis_client.geosearch(
            riders_geo_key(),
            longitude=longitude,
            latitude=latitude,
            radius=resolved_radius,
            unit="km",
            sort="ASC",
            withdist=True,
            count=initial_count,
        )
    except RedisError as exc:
        raise RedisUnavailableError() from exc

    results = _filter_candidates(db, redis_client, raw_candidates, excluded_set, resolved_limit)

    # If nearby candidates were filtered out (offline/full-capacity/excluded) and more exist in radius, expand retrieval
    if len(raw_candidates) == initial_count and (
        len(results) < resolved_limit or results[-1]["distance_km"] >= float(raw_candidates[-1][1])
    ):
        try:
            all_candidates = redis_client.geosearch(
                riders_geo_key(),
                longitude=longitude,
                latitude=latitude,
                radius=resolved_radius,
                unit="km",
                sort="ASC",
                withdist=True,
            )
        except RedisError as exc:
            raise RedisUnavailableError() from exc
        results = _filter_candidates(db, redis_client, all_candidates, excluded_set, resolved_limit)

    return results


def find_riders_for_restaurant(
    db: Session,
    redis_client: redis.Redis,
    restaurant_id: UUID,
    radius_km: float | None = None,
    limit: int | None = None,
    excluded_rider_ids: set[UUID] | list[UUID] | None = None,
) -> list[dict]:
    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise RestaurantNotFoundError()
    if not restaurant.is_active:
        raise RestaurantUnavailableError()

    return find_nearest_available_riders(
        db=db,
        redis_client=redis_client,
        latitude=restaurant.latitude,
        longitude=restaurant.longitude,
        radius_km=radius_km,
        limit=limit,
        excluded_rider_ids=excluded_rider_ids,
    )
