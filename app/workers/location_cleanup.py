import logging
import signal
import time

import redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import (
    close_redis,
    init_redis,
    rider_location_key,
    rider_online_key,
    riders_geo_key,
    riders_last_seen_key,
)

logger = logging.getLogger("tomato.location_cleanup")

_CLEANUP_STALE_RIDER_LUA = """
if redis.call('EXISTS', KEYS[3]) == 1 then
    return 0
end
local score = redis.call('ZSCORE', KEYS[2], ARGV[1])
if not score or tonumber(score) > tonumber(ARGV[2]) then
    return 0
end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('ZREM', KEYS[2], ARGV[1])
redis.call('DEL', KEYS[4])
return 1
"""


def cleanup_stale_locations(
    redis_client: redis.Redis,
    ttl_seconds: int | None = None,
    batch_size: int = 200,
    now_timestamp: int | None = None,
) -> int:
    ttl = ttl_seconds if ttl_seconds is not None else settings.rider_location_ttl_seconds
    current_ts = int(time.time()) if now_timestamp is None else now_timestamp
    cutoff = current_ts - ttl

    stale_riders = redis_client.zrangebyscore(
        riders_last_seen_key(),
        min="-inf",
        max=cutoff,
        start=0,
        num=batch_size,
    )
    if not stale_riders:
        return 0

    removed = 0
    geo_key = riders_geo_key()
    last_seen_key = riders_last_seen_key()
    for rider_id in stale_riders:
        res = redis_client.eval(
            _CLEANUP_STALE_RIDER_LUA,
            4,
            geo_key,
            last_seen_key,
            rider_online_key(rider_id),
            rider_location_key(rider_id),
            str(rider_id),
            str(cutoff),
        )
        removed += int(res or 0)
    return removed


def run_cleanup_loop() -> None:
    running = True

    def _stop(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    client = init_redis()
    backoff = 1
    try:
        while running:
            try:
                removed = cleanup_stale_locations(client)
                if removed:
                    logger.info("Removed %d stale rider locations", removed)
                backoff = 1
                time.sleep(settings.rider_cleanup_interval_seconds)
            except RedisError as exc:
                logger.warning("Redis error during location cleanup: %s", exc)
                time.sleep(min(backoff, 30))
                backoff = min(backoff * 2, 30)
    finally:
        close_redis()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_cleanup_loop()
