import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.redis import get_redis_client
from app.database import SessionLocal
from app.models import DeliveryOffer, DispatchOutbox, OfferStatus, Order, OrderStatus, OutboxStatus, PaymentStatus, Rider
from app.services.capacity_service import reserved_slots
from app.services.dispatch_locks import db_now
from app.services.offer_service import expire_offer
from app.services.outbox_service import enqueue_dispatch_outbox_event
from app.workers.offer_expiration_worker import expire_pending_offers

logger = logging.getLogger("tomato.dispatch_recovery")


def audit_capacity(db: Session, batch_size: int = 100) -> int:
    # Only the scan cursor is cached. A cache reset starts a new audit cycle.
    client = get_redis_client()
    key = "tomato:dispatch:audit_cursor"
    cursor = client.get(key)
    assigned = (select(func.count(Order.id))
                .where(Order.rider_id == Rider.id, Order.status.in_([OrderStatus.READY, OrderStatus.PICKED_UP]))
                .correlate(Rider).scalar_subquery())
    rows = db.execute(
        select(Rider.id, Rider.capacity, Rider.active_orders, assigned.label("actual"), reserved_slots().label("pending"))
        .where(Rider.id > (UUID(cursor) if cursor else UUID(int=0))).order_by(Rider.id).limit(batch_size)
    ).all()
    problems = 0
    for row in rows:
        if row.actual != row.active_orders or row.active_orders + row.pending > row.capacity:
            problems += 1
            logger.error("CAPACITY_MISMATCH rider_id=%s actual=%d counter=%d pending=%d capacity=%d",
                         row.id, row.actual, row.active_orders, row.pending, row.capacity)
    if len(rows) == batch_size:
        client.set(key, str(rows[-1].id))
    else:
        client.delete(key)
    return problems


def recover_stale_dispatch(db: Session, batch_size: int = 100) -> int:
    expire_pending_offers(db, batch_size)
    orphans = db.execute(
        select(DeliveryOffer.order_id, DeliveryOffer.rider_id, DeliveryOffer.id)
        .join(Order, Order.id == DeliveryOffer.order_id)
        .where(DeliveryOffer.status == OfferStatus.PENDING,
               or_(Order.rider_id.is_not(None), Order.status != OrderStatus.READY))
        .limit(batch_size)
    ).all()
    for ref in orphans:
        expire_offer(db, *ref)

    now = db_now(db)
    interval = settings.dispatch_recovery_interval_seconds
    pending = exists().where(DeliveryOffer.order_id == Order.id, DeliveryOffer.status == OfferStatus.PENDING)
    # Publishers reclaim expired leases themselves, including after a broker outage.
    # Give confirmed tasks time to reach consumers before replacing lost work.
    in_flight = exists().where(
        DispatchOutbox.aggregate_id == Order.id,
        or_(DispatchOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.PROCESSING]),
            DispatchOutbox.published_at > now - timedelta(seconds=interval)),
    )
    ids = db.scalars(
        select(Order.id).where(Order.status == OrderStatus.READY, Order.payment_status == PaymentStatus.SUCCEEDED,
                               Order.rider_id.is_(None), ~pending, ~in_flight)
        .order_by(Order.ready_at.asc().nulls_last(), Order.created_at, Order.id)
        .limit(batch_size).with_for_update(skip_locked=True)
    ).all()
    for order_id in ids:
        enqueue_dispatch_outbox_event(
            db, order_id=order_id, event_type="ORDER_RECOVERY",
            deduplication_key=f"ORDER_RECOVERY:{order_id}:{int(now.timestamp()) // interval}",
        )
        logger.info("DISPATCH_RECOVERED order_id=%s", order_id)
    db.commit()
    return len(ids)


@celery_app.task(name="app.workers.dispatch_recovery_worker.recover_dispatch_task", acks_late=True)
def recover_dispatch_task() -> int:
    with SessionLocal() as db:
        recovered = recover_stale_dispatch(db)
        audit_capacity(db)
        return recovered
