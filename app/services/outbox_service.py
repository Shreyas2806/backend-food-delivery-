import logging
import random
import uuid
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.dispatch_outbox import DispatchOutbox, OutboxStatus

logger = logging.getLogger("tomato.outbox")


def enqueue_dispatch_outbox_event(
    db: Session,
    *,
    order_id: UUID,
    event_type: str = "ORDER_READY",
    deduplication_key: str | None = None,
    payload: dict | None = None,
    due_at: datetime | None = None,
) -> None:
    """Insert a dispatch outbox row inside the caller's active transaction."""
    now = datetime.now(timezone.utc)
    dedup_key = deduplication_key or f"{event_type}:{order_id}:{uuid.uuid4().hex}"
    event_payload = payload or {"order_id": str(order_id)}
    stmt = (
        pg_insert(DispatchOutbox)
        .values(
            id=uuid.uuid4(),
            event_type=event_type,
            aggregate_id=order_id,
            deduplication_key=dedup_key,
            payload=event_payload,
            status=OutboxStatus.PENDING,
            retry_count=0,
            next_attempt_at=due_at or now,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["deduplication_key"])
    )
    db.execute(stmt)
    logger.info("DISPATCH_EVENT_CREATED order_id=%s event_type=%s", order_id, event_type)


def claim_due_outbox_events(
    db: Session,
    batch_size: int | None = None,
    lease_seconds: int = 30,
) -> list[DispatchOutbox]:
    """Claim due PENDING or expired PROCESSING events using FOR UPDATE SKIP LOCKED."""
    limit = batch_size or settings.outbox_batch_size
    now = datetime.now(timezone.utc)
    lease_until = now + timedelta(seconds=lease_seconds)

    events = list(
        db.scalars(
            select(DispatchOutbox)
            .where(
                or_(
                    (DispatchOutbox.status == OutboxStatus.PENDING) & (DispatchOutbox.next_attempt_at <= now),
                    (DispatchOutbox.status == OutboxStatus.PROCESSING) & (DispatchOutbox.lease_expires_at <= now),
                )
            )
            .order_by(DispatchOutbox.next_attempt_at.asc(), DispatchOutbox.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        ).all()
    )
    if not events:
        return []

    for event in events:
        event.status = OutboxStatus.PROCESSING
        event.processing_started_at = now
        event.lease_expires_at = lease_until
    db.commit()
    return events


def mark_outbox_published(db: Session, event_id: UUID, claim: datetime) -> bool:
    now = datetime.now(timezone.utc)
    event = db.get(DispatchOutbox, event_id, with_for_update=True, populate_existing=True)
    if event is None or event.status != OutboxStatus.PROCESSING or event.processing_started_at != claim:
        return False
    event.status = OutboxStatus.PUBLISHED
    event.published_at = now
    event.lease_expires_at = None
    event.last_error = None
    db.commit()
    logger.info("DISPATCH_EVENT_PUBLISHED order_id=%s event_id=%s", event.aggregate_id, event.id)
    return True


def mark_outbox_retry(db: Session, event_id: UUID, claim: datetime, error_message: str, max_retries: int = 10) -> None:
    now = datetime.now(timezone.utc)
    event = db.get(DispatchOutbox, event_id, with_for_update=True, populate_existing=True)
    if event is None or event.status != OutboxStatus.PROCESSING or event.processing_started_at != claim:
        return
    event.retry_count += 1
    event.last_error = error_message[:500]
    event.lease_expires_at = None
    if event.retry_count >= max_retries:
        event.status = OutboxStatus.FAILED
    else:
        backoff = min(2 ** min(event.retry_count, 6), settings.dispatch_max_retry_interval_seconds)
        event.status = OutboxStatus.PENDING
        event.next_attempt_at = now + timedelta(seconds=backoff * random.uniform(0.85, 1.0))
    db.commit()
