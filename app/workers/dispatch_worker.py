import logging
import random
from time import monotonic
from uuid import UUID

from celery.exceptions import Reject
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.exceptions import AppError, RedisUnavailableError
from app.core.redis import get_redis_client
from app.database import SessionLocal
from app.services.dispatch_service import dispatch_order_by_id

logger = logging.getLogger("tomato.dispatch_worker")


@celery_app.task(name="app.workers.dispatch_worker.dispatch_order", bind=True, max_retries=5, acks_late=True)
def dispatch_order(self, order_id=None, *extra, **unknown) -> str:
    start = monotonic()
    try:
        if extra or unknown or not isinstance(order_id, str):
            raise ValueError
        order_uuid = UUID(order_id)
    except ValueError:
        logger.error("DISPATCH_FAILED task_id=%s error_code=INVALID_TASK", self.request.id)
        raise Reject("Invalid dispatch payload", requeue=False) from None

    try:
        with SessionLocal() as db:
            offer = dispatch_order_by_id(db, get_redis_client(), order_uuid)
            return str(offer.id) if offer else "NO_OFFER"
    except (RedisUnavailableError, RedisError, SQLAlchemyError) as exc:
        retries = self.request.retries
        code = type(exc).__name__
        if retries >= self.max_retries:
            logger.error("DISPATCH_FAILED order_id=%s task_id=%s error_code=%s", order_id, self.request.id, code)
            raise Reject(code, requeue=False) from None
        delay = min(settings.dispatch_retry_interval_seconds * 2 ** retries,
                    settings.dispatch_max_retry_interval_seconds)
        logger.warning("DISPATCH_RETRY order_id=%s attempt_number=%d error_code=%s", order_id, retries + 1, code)
        raise self.retry(countdown=delay * random.uniform(0.85, 1.0)) from None
    except AppError as exc:
        logger.info("DISPATCH_SKIPPED order_id=%s error_code=%s", order_id, exc.code)
        return exc.code
    except Exception as exc:
        logger.error("DISPATCH_FAILED order_id=%s error_code=%s", order_id, type(exc).__name__)
        raise Reject("Unexpected dispatch failure", requeue=False) from None
    finally:
        logger.info("DISPATCH_FINISHED order_id=%s task_id=%s processing_duration_ms=%.2f",
                    order_uuid, self.request.id, 1000 * (monotonic() - start))
