import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    OfferAlreadyAcceptedError,
    OfferAlreadyRejectedError,
    OfferExpiredError,
    OfferNotPendingError,
    RiderAccessDeniedError,
    RiderNotFoundError,
)
from app.models.delivery_offer import DeliveryOffer, OfferStatus
from app.models.order import Order, OrderStatus
from app.models.rider import Rider
from app.models.user import User
from app.services.dispatch_locks import db_now, lock_owned_offer, lock_order, lock_rider, lock_offer
from app.services.outbox_service import enqueue_dispatch_outbox_event

logger = logging.getLogger("tomato.offers")


def list_rider_offers(db: Session, rider_id: UUID, current_user: User) -> list[dict]:
    rider = db.scalar(select(Rider).where(Rider.id == rider_id))
    if rider is None:
        raise RiderNotFoundError()
    if rider.user_id != current_user.id:
        raise RiderAccessDeniedError("Riders can only view their own delivery offers")

    offers = db.scalars(
        select(DeliveryOffer)
        .join(Order, DeliveryOffer.order_id == Order.id)
        .where(
            DeliveryOffer.rider_id == rider.id,
            DeliveryOffer.status == OfferStatus.PENDING,
            DeliveryOffer.expires_at > func.statement_timestamp(),
            Order.status == OrderStatus.READY,
            Order.rider_id.is_(None),
        )
        .order_by(DeliveryOffer.offered_at.asc(), DeliveryOffer.id.asc())
    ).all()

    return [{"offer_id": offer.id, "order_id": offer.order_id} for offer in offers]


def reject_rider_offer(
    db: Session,
    rider_id: UUID,
    offer_id: UUID,
    current_user: User,
) -> dict:
    locked_order, _, offer = lock_owned_offer(db, rider_id, offer_id, current_user.id)
    now = db_now(db)
    if offer.status == OfferStatus.ACCEPTED:
        raise OfferAlreadyAcceptedError()
    if offer.status == OfferStatus.REJECTED:
        raise OfferAlreadyRejectedError()
    if offer.status == OfferStatus.EXPIRED or (offer.status == OfferStatus.PENDING and now >= offer.expires_at):
        raise OfferExpiredError()
    if offer.status != OfferStatus.PENDING:
        raise OfferNotPendingError()

    if locked_order is None or locked_order.rider_id is not None or locked_order.status != OrderStatus.READY:
        raise OfferNotPendingError()

    offer.status = OfferStatus.REJECTED
    offer.rejected_at = now
    offer.updated_at = now

    enqueue_dispatch_outbox_event(
        db, order_id=locked_order.id, event_type="ORDER_REDISPATCH",
        deduplication_key=f"ORDER_REDISPATCH:{locked_order.id}:{offer.id}",
    )

    db.commit()
    logger.info("OFFER_REJECTED order_id=%s rider_id=%s offer_id=%s", offer.order_id, rider_id, offer.id)
    return {
        "offer_id": offer.id,
        "order_id": offer.order_id,
        "status": OfferStatus.REJECTED,
        "message": "Offer rejected successfully",
    }


def expire_offer(db: Session, order_id: UUID, rider_id: UUID, offer_id: UUID) -> bool:
    order = lock_order(db, order_id)
    lock_rider(db, rider_id)
    offer = lock_offer(db, offer_id)
    now = db_now(db)
    if (not order or not offer or offer.status != OfferStatus.PENDING or
            offer.order_id != order_id or offer.rider_id != rider_id):
        db.rollback()
        return False
    if order.rider_id is not None or order.status != OrderStatus.READY:
        offer.status = OfferStatus.CANCELLED
        offer.updated_at = now
        db.commit()
        return False
    if offer.expires_at > now:
        db.rollback()
        return False
    offer.status = OfferStatus.EXPIRED
    offer.expired_at = offer.updated_at = now
    enqueue_dispatch_outbox_event(
        db, order_id=order_id, event_type="ORDER_REDISPATCH",
        deduplication_key=f"ORDER_EXPIRED_REDISPATCH:{order_id}:{offer_id}",
    )
    db.commit()
    logger.info("OFFER_EXPIRED order_id=%s rider_id=%s offer_id=%s", order_id, rider_id, offer_id)
    return True
