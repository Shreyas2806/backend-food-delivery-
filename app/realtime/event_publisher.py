"""Best-effort, post-commit wakeups. PostgreSQL remains authoritative."""
import logging

from redis.exceptions import RedisError

from app.core.redis import get_redis_client, order_assignment_channel, order_status_channel
from app.models.order import OrderStatus
from app.schemas.tracking import OrderNotice

logger = logging.getLogger("tomato.tracking")


def _publish(channel, notice):
    try:
        get_redis_client().publish(channel, notice.model_dump_json())
    except (RedisError, OSError):
        logger.warning("TRACKING_PUBLISH_UNAVAILABLE order_id=%s", notice.order_id)


def publish_order_status_event(order):
    _publish(order_status_channel(order.id), OrderNotice(
        order_id=order.id, rider_id=order.rider_id, status=order.status, timestamp=order.updated_at,
    ))


def publish_rider_assignment_event(order_id, rider_id, assigned_at):
    _publish(order_assignment_channel(order_id), OrderNotice(
        order_id=order_id, rider_id=rider_id, status=OrderStatus.READY, timestamp=assigned_at,
    ))
