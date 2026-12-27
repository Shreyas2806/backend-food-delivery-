from threading import RLock
from collections.abc import Generator
from uuid import UUID

import redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.exceptions import RedisUnavailableError

_pool: redis.ConnectionPool | None = None
_client: redis.Redis | None = None


def riders_geo_key() -> str:
    """Sorted set / GEO index storing active rider coordinates."""
    return "tomato:riders:geo"


def rider_online_key(rider_id: UUID | str) -> str:
    """TTL-backed presence key ('1') indicating a rider is online."""
    return f"tomato:rider:{rider_id}:online"


def rider_location_key(rider_id: UUID | str) -> str:
    """Temporary hash storing rider_id, lat, lng, last_seen, and updated_at."""
    return f"tomato:rider:{rider_id}:location"


def riders_last_seen_key() -> str:
    """Sorted set mapping rider UUIDs to server-generated last_seen Unix timestamps."""
    return "tomato:riders:last_seen"


def order_status_channel(order_id: UUID | str) -> str:
    return f"tomato:order:{order_id}:status"


def order_assignment_channel(order_id: UUID | str) -> str:
    return f"tomato:order:{order_id}:assignment"


def rider_location_channel(rider_id: UUID | str) -> str:
    """Redis Pub/Sub channel for live rider location update notifications."""
    return f"tomato:rider:{rider_id}:location_updates"


_lifecycle = RLock()
_owners = 0


def acquire_redis():
    """Share a process pool across overlapping ASGI lifespans."""
    global _owners
    with _lifecycle:
        client = init_redis()
        _owners += 1
        return client


def release_redis():
    global _owners
    with _lifecycle:
        _owners -= 1
        if not _owners:
            close_redis()


def init_redis() -> redis.Redis:
    with _lifecycle:
        return _initialize()


def _initialize() -> redis.Redis:
    global _pool, _client
    if _client is not None:
        return _client
    password = settings.redis_password.strip() if settings.redis_password else None
    _pool = redis.ConnectionPool(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=password or None,
        max_connections=settings.redis_max_connections,
        socket_timeout=settings.redis_socket_timeout_seconds,
        socket_connect_timeout=settings.redis_connect_timeout_seconds,
        decode_responses=True,
    )
    _client = redis.Redis(connection_pool=_pool)
    return _client


def close_redis() -> None:
    global _pool, _client
    if _client is not None:
        try:
            _client.close()
        except Exception:
            pass
        _client = None
    if _pool is not None:
        try:
            _pool.disconnect()
        except Exception:
            pass
        _pool = None


def get_redis_client() -> redis.Redis:
    with _lifecycle:
        return _initialize()


def get_redis() -> Generator[redis.Redis, None, None]:
    yield get_redis_client()


def check_redis() -> bool:
    try:
        client = get_redis_client()
        return bool(client.ping())
    except RedisError:
        return False


def ensure_redis_available(client: redis.Redis) -> None:
    try:
        if not client.ping():
            raise RedisUnavailableError()
    except RedisError as exc:
        raise RedisUnavailableError() from exc
