import logging
import random
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.metrics import metric
from app.services.dispatch_ranking import rank
from app.models import (
    DeliveryOffer, DispatchOutbox, OfferStatus, Order, OrderStatus, OutboxStatus, PaymentStatus, User,
)
from app.services.capacity_service import has_available_offer_capacity
from app.services.dispatch_locks import db_now, lock_order, lock_rider
from app.services.geo_service import find_riders_for_restaurant
from app.services.location_service import is_rider_online
from app.services.offer_service import expire_offer
from app.services.outbox_service import enqueue_dispatch_outbox_event

logger = logging.getLogger("tomato.dispatch")


def eligible(order: Order | None) -> bool:
    return bool(order and order.status == OrderStatus.READY and
                order.payment_status == PaymentStatus.SUCCEEDED and order.rider_id is None)


def _candidates(db, client, restaurant_id, excluded, order, now):
    radius = settings.dispatch_search_radius_km
    while True:
        batch = find_riders_for_restaurant(
            db, client, restaurant_id, radius_km=radius,
            limit=settings.dispatch_candidate_limit, excluded_rider_ids=excluded,
        )
        if batch:
            yield from rank(db, client, order, batch, now)
            excluded.update(item["rider_id"] for item in batch)
            if len(batch) == settings.dispatch_candidate_limit:
                continue
        if radius >= settings.dispatch_max_radius_km:
            return
        radius = min(settings.dispatch_max_radius_km, radius + settings.dispatch_radius_increment_km)


def _retry_later(db, order_id, attempt):
    # Caller owns the order lock. Coalesce duplicates even after a broker redelivery.
    previous = db.scalar(select(DispatchOutbox).where(
        DispatchOutbox.aggregate_id == order_id,
        DispatchOutbox.event_type == "ORDER_RETRY",
    ).order_by(DispatchOutbox.created_at.desc()).limit(1))
    now = db_now(db)
    misses = 1
    if previous and previous.payload.get("attempt") == attempt:
        if previous.next_attempt_at > now and previous.status == OutboxStatus.PENDING:
            db.rollback()
            return
        misses += previous.payload.get("misses", 0)
    ceiling = settings.dispatch_max_retry_interval_seconds
    delay = min(ceiling, settings.dispatch_retry_interval_seconds * 2 ** min(misses - 1, 12))
    delay *= random.uniform(0.85, 1.0)
    enqueue_dispatch_outbox_event(
        db, order_id=order_id, event_type="ORDER_RETRY",
        deduplication_key=f"ORDER_RETRY:{order_id}:{attempt}:{misses}",
        payload={"order_id": str(order_id), "attempt": attempt, "misses": misses},
        due_at=now + timedelta(seconds=delay),
    )
    db.commit()
    logger.info("NO_AVAILABLE_RIDER order_id=%s retry_seconds=%.2f", order_id, delay)


def dispatch_order_by_id(db: Session, redis_client: redis.Redis, order_id: UUID) -> DeliveryOffer | None:
    logger.info("DISPATCH_STARTED order_id=%s", order_id)
    order = db.get(Order, order_id, populate_existing=True)
    if not eligible(order):
        return None
    restaurant_id = order.restaurant_id
    now = db_now(db)
    history = db.execute(select(
        DeliveryOffer.id, DeliveryOffer.rider_id, DeliveryOffer.status, DeliveryOffer.attempt_number,
        DeliveryOffer.expires_at, DeliveryOffer.updated_at,
    ).where(DeliveryOffer.order_id == order_id).order_by(DeliveryOffer.attempt_number.desc())).all()
    if any(row.status == OfferStatus.ACCEPTED for row in history):
        return None
    for row in history:
        if row.status == OfferStatus.PENDING:
            if row.expires_at <= now:
                expire_offer(db, order_id, row.rider_id, row.id)
            return None

    # Prefer untried riders. Only revisit previous riders after exhausting the radius
    # and waiting out their individual cooldown.
    attempt = history[0].attempt_number if history else 0
    previous = {row.rider_id for row in history}
    cutoff = now - timedelta(seconds=settings.dispatch_round_cooldown_seconds)
    cooling = {row.rider_id for row in history if row.updated_at > cutoff}
    rounds = [previous]
    if previous - cooling:
        rounds.append(cooling)

    def still_current():
        # The GEO lookup runs outside locks. Another task may have completed a
        # whole offer/rejection cycle while we were searching.
        if not eligible(lock_order(db, order_id)):
            return False
        latest = db.scalar(select(DeliveryOffer.attempt_number)
                           .where(DeliveryOffer.order_id == order_id)
                           .order_by(DeliveryOffer.attempt_number.desc()).limit(1))
        return (latest or 0) == attempt

    for exclusions in rounds:
        for candidate in _candidates(db, redis_client, restaurant_id, exclusions, order, now):
            rider_id = candidate["rider_id"]
            logger.info("RIDER_CANDIDATES_FOUND order_id=%s rider_id=%s", order_id, rider_id)
            if not still_current():
                db.rollback()
                return None
            rider = lock_rider(db, rider_id)
            if (not rider or not rider.is_available or
                    not db.scalar(select(User.is_active).where(User.id == rider.user_id)) or
                    not is_rider_online(redis_client, rider_id) or
                    not has_available_offer_capacity(db, rider, db_now(db))):
                db.rollback()
                continue
            offered = db_now(db)
            offer = DeliveryOffer(
                order_id=order_id, rider_id=rider_id, attempt_number=attempt + 1,
                distance_km=Decimal(str(candidate["distance_km"])).quantize(Decimal("0.001")),
                offered_at=offered, expires_at=offered + timedelta(seconds=settings.dispatch_offer_timeout_seconds),
                created_at=offered, updated_at=offered,
            )
            db.add(offer)
            db.commit()
            metric("offer", latency_ms=(offered-order.ready_at).total_seconds()*1000 if order.ready_at else None,
                   surge=int(settings.enable_surge_aware_dispatch), batch=int("batch" in candidate),
                   saving_km=candidate.get("batch", (0,0,0))[1], extra_minutes=candidate.get("batch", (0,0,0))[2])
            logger.info("OFFER_CREATED order_id=%s rider_id=%s offer_id=%s attempt_number=%d distance_km=%s",
                        order_id, rider_id, offer.id, offer.attempt_number, offer.distance_km)
            return offer
    if still_current():
        _retry_later(db, order_id, attempt)
    else:
        db.rollback()
    return None
