import json
from datetime import datetime, timezone
from uuid import UUID

import redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    RedisUnavailableError,
    RiderAccessDeniedError,
    RiderLocationNotFoundError,
    RiderNotFoundError,
)
from app.core.redis import (
    rider_location_channel,
    rider_location_key,
    rider_online_key,
    riders_geo_key,
    riders_last_seen_key,
)
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.schemas.location import RiderLocationEvent, RiderLocationRequest

_UPDATE_LOCATION_LUA = """
local previous = redis.call('HGET', KEYS[3], 'updated_at')
if previous and previous > ARGV[6] then return 0 end
redis.call('GEOADD', KEYS[1], ARGV[2], ARGV[3], ARGV[1])
redis.call('SET', KEYS[2], '1', 'EX', tonumber(ARGV[4]))
redis.call('HSET', KEYS[3],
    'rider_id', ARGV[1],
    'lat', ARGV[3],
    'lng', ARGV[2],
    'last_seen', ARGV[5],
    'updated_at', ARGV[6]
)
redis.call('EXPIRE', KEYS[3], tonumber(ARGV[4]))
redis.call('ZADD', KEYS[4], tonumber(ARGV[5]), ARGV[1])
redis.call('PUBLISH', KEYS[5], ARGV[7])
return 1
"""


def update_rider_location(
    db: Session,
    redis_client: redis.Redis,
    rider_id: UUID,
    current_user: User,
    payload: RiderLocationRequest,
) -> dict:
    rider = db.scalar(select(Rider).where(Rider.id == rider_id))
    if rider is None:
        raise RiderNotFoundError()
    if rider.user_id != current_user.id:
        raise RiderAccessDeniedError("Riders can only update their own location")

    now = datetime.now(timezone.utc)
    last_seen_unix = int(now.timestamp())
    updated_at_iso = now.isoformat(timespec="microseconds").replace("+00:00", "Z")
    event_json = RiderLocationEvent(
        rider_id=rider.id,
        lat=payload.lat,
        lng=payload.lng,
        timestamp=now,
    ).model_dump_json()

    try:
        applied = redis_client.eval(
            _UPDATE_LOCATION_LUA,
            5,
            riders_geo_key(),
            rider_online_key(rider.id),
            rider_location_key(rider.id),
            riders_last_seen_key(),
            rider_location_channel(rider.id),
            str(rider.id),
            f"{payload.lng:.8f}",
            f"{payload.lat:.8f}",
            str(settings.rider_location_ttl_seconds),
            str(last_seen_unix),
            updated_at_iso,
            event_json,
        )
    except RedisError as exc:
        raise RedisUnavailableError() from exc

    return {
        "rider_id": rider.id,
        "lat": payload.lat,
        "lng": payload.lng,
        "is_online": True,
        "last_seen": now,
        "message": "Location updated successfully" if applied else "Newer location already stored",
    }


def is_rider_online(redis_client: redis.Redis, rider_id: UUID | str) -> bool:
    try:
        return bool(redis_client.exists(rider_online_key(rider_id)))
    except RedisError as exc:
        raise RedisUnavailableError() from exc


def get_rider_last_seen(redis_client: redis.Redis, rider_id: UUID | str) -> datetime | None:
    try:
        score = redis_client.zscore(riders_last_seen_key(), str(rider_id))
    except RedisError as exc:
        raise RedisUnavailableError() from exc
    if score is None:
        return None
    return datetime.fromtimestamp(int(score), tz=timezone.utc)


def get_rider_location(redis_client: redis.Redis, rider_id: UUID | str) -> dict | None:
    try:
        pipe = redis_client.pipeline(transaction=False)
        pipe.exists(rider_online_key(rider_id))
        pipe.hgetall(rider_location_key(rider_id))
        online_exists, loc_data = pipe.execute()
    except RedisError as exc:
        raise RedisUnavailableError() from exc

    if not online_exists or not loc_data or "lat" not in loc_data or "lng" not in loc_data:
        return None

    last_seen_raw = loc_data.get("last_seen")
    last_seen = (
        datetime.fromtimestamp(int(last_seen_raw), tz=timezone.utc)
        if last_seen_raw and str(last_seen_raw).isdigit()
        else datetime.now(timezone.utc)
    )
    return {
        "rider_id": UUID(str(rider_id)),
        "lat": float(loc_data["lat"]),
        "lng": float(loc_data["lng"]),
        "is_online": True,
        "last_seen": last_seen,
    }


def get_rider_location_for_actor(
    db: Session,
    redis_client: redis.Redis,
    rider_id: UUID,
    current_user: User,
) -> dict:
    rider = db.scalar(select(Rider).where(Rider.id == rider_id))
    if rider is None:
        raise RiderNotFoundError()
    if current_user.role != UserRole.ADMIN and rider.user_id != current_user.id:
        raise RiderAccessDeniedError()

    location = get_rider_location(redis_client, rider.id)
    if location is None:
        raise RiderLocationNotFoundError()
    return location
