import logging
import signal
import time

from app.core.celery_app import celery_app
from app.core.config import settings
from app.database import SessionLocal
from app.services.outbox_service import (
    claim_due_outbox_events,
    mark_outbox_published,
    mark_outbox_retry,
)

logger = logging.getLogger("tomato.outbox_worker")


def publish_pending_outbox_events(batch_size: int | None = None) -> int:
    db = SessionLocal()
    try:
        events = claim_due_outbox_events(db, batch_size=batch_size)
    finally:
        db.close()

    if not events:
        return 0

    published_count = 0
    for event in events:
        order_id = str(event.payload.get("order_id") or event.aggregate_id)
        try:
            celery_app.send_task(
                "app.workers.dispatch_worker.dispatch_order",
                args=[order_id],
                queue="dispatch",
                retry=False,
                delivery_mode=2,
                confirm_timeout=5,
                routing_key="dispatch",
            )
        except Exception as exc:
            err_db = SessionLocal()
            try:
                mark_outbox_retry(err_db, event.id, event.processing_started_at, type(exc).__name__)
            finally:
                err_db.close()
            logger.warning("DISPATCH_RETRY event_id=%s error_code=BROKER_UNAVAILABLE", event.id)
            continue

        pub_db = SessionLocal()
        try:
            if mark_outbox_published(pub_db, event.id, event.processing_started_at):
                published_count += 1
        finally:
            pub_db.close()

    return published_count


def run_outbox_loop() -> None:
    running = True

    def _stop(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    while running:
        try:
            published = publish_pending_outbox_events()
            if published == 0:
                time.sleep(settings.outbox_poll_interval_seconds)
        except Exception as exc:
            logger.warning("DISPATCH_FAILED error_code=%s", type(exc).__name__)
            time.sleep(settings.outbox_poll_interval_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_outbox_loop()
