import logging
from uuid import UUID

import redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.metrics import metric
from app.core.exceptions import (
    OfferAlreadyAcceptedError,
    OfferAlreadyRejectedError,
    OfferExpiredError,
    OfferNotPendingError,
    OrderAlreadyAssignedError,
    OrderNotReadyError,
    PaymentRequiredError,
    RiderCapacityExceededError,
    RiderOfflineError,
    RiderUnavailableError,
)
from app.models.delivery_offer import OfferStatus
from app.models.order import OrderStatus, PaymentStatus
from app.models.user import User
from app.realtime.event_publisher import publish_rider_assignment_event
from app.services.dispatch_locks import db_now, lock_owned_offer
from app.services.location_service import is_rider_online

logger = logging.getLogger("tomato.assignment")


def accept_rider_offer(
    db: Session,
    redis_client: redis.Redis,
    rider_id: UUID,
    offer_id: UUID,
    current_user: User,
) -> dict:
    order, rider, offer = lock_owned_offer(db, rider_id, offer_id, current_user.id)
    if order is None:
        raise OrderNotReadyError()
    now = db_now(db)

    # Idempotent retry if this exact offer was already accepted by this rider
    if (
        offer.status == OfferStatus.ACCEPTED
        and offer.rider_id == rider_id
        and order.rider_id == rider_id
    ):
        return {
            "message": "Order assigned successfully",
            "offer_id": offer.id,
            "order_id": order.id,
            "rider_id": rider.id,
            "offer_status": OfferStatus.ACCEPTED,
            "order_status": order.status,
            "active_orders": rider.active_orders,
            "capacity": rider.capacity,
        }

    if offer.status == OfferStatus.EXPIRED:
        raise OfferExpiredError()
    if offer.status == OfferStatus.REJECTED:
        raise OfferAlreadyRejectedError()
    if offer.status == OfferStatus.ACCEPTED:
        raise OfferAlreadyAcceptedError()
    if offer.status != OfferStatus.PENDING:
        raise OfferNotPendingError()

    if now >= offer.expires_at:
        raise OfferExpiredError()

    if order.status != OrderStatus.READY:
        raise OrderNotReadyError()
    if order.payment_status != PaymentStatus.SUCCEEDED:
        raise PaymentRequiredError()
    if order.rider_id is not None:
        raise OrderAlreadyAssignedError()

    if not rider.is_available or not db.scalar(select(User.is_active).where(User.id == rider.user_id)):
        raise RiderUnavailableError()
    if not is_rider_online(redis_client, rider.id):
        raise RiderOfflineError()
    if rider.active_orders >= rider.capacity:
        raise RiderCapacityExceededError()

    # Redis I/O or a row lock may have used the last part of the offer window.
    now = db_now(db)
    if now >= offer.expires_at:
        raise OfferExpiredError()

    # Conditional atomic SQL updates inside the same transaction
    new_active = db.scalar(
        text(
            "UPDATE riders SET active_orders = active_orders + 1, updated_at = :now "
            "WHERE id = :rider_id AND active_orders < capacity "
            "RETURNING active_orders"
        ),
        {"now": now, "rider_id": rider.id},
    )
    if new_active is None:
        db.rollback()
        raise RiderCapacityExceededError()

    assigned_order_id = db.scalar(
        text(
            "UPDATE orders SET rider_id = :rider_id, assigned_at = :now, updated_at = :now "
            "WHERE id = :order_id AND rider_id IS NULL AND status = 'READY' "
            "RETURNING id"
        ),
        {"rider_id": rider.id, "now": now, "order_id": order.id},
    )
    if assigned_order_id is None:
        db.rollback()
        raise OrderAlreadyAssignedError()

    offer.status = OfferStatus.ACCEPTED
    offer.accepted_at = now
    offer.updated_at = now
    db.commit()
    metric("assignment", success=1, latency_ms=(now-order.ready_at).total_seconds()*1000 if order.ready_at else None)
    publish_rider_assignment_event(order.id, rider.id, now)

    logger.info(
        "OFFER_ACCEPTED ORDER_ASSIGNED order_id=%s rider_id=%s offer_id=%s active_orders=%d",
        order.id,
        rider.id,
        offer.id,
        int(new_active),
    )
    return {
        "message": "Order assigned successfully",
        "offer_id": offer.id,
        "order_id": order.id,
        "rider_id": rider.id,
        "offer_status": OfferStatus.ACCEPTED,
        "order_status": OrderStatus.READY,
        "active_orders": int(new_active),
        "capacity": rider.capacity,
    }
