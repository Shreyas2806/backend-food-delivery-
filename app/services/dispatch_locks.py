"""Lock relationships in one order and always reload rows after a lock wait."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.exceptions import (
    OfferAccessDeniedError, OfferNotFoundError, RiderAccessDeniedError, RiderNotFoundError,
)
from app.models import DeliveryOffer, Order, Rider


def db_now(db: Session) -> datetime:
    return db.scalar(text("SELECT clock_timestamp()"))


def lock_order(db: Session, order_id: UUID) -> Order | None:
    return db.get(Order, order_id, with_for_update=True, populate_existing=True)


def lock_rider(db: Session, rider_id: UUID) -> Rider | None:
    return db.get(Rider, rider_id, with_for_update=True, populate_existing=True)


def lock_offer(db: Session, offer_id: UUID) -> DeliveryOffer | None:
    return db.get(DeliveryOffer, offer_id, with_for_update=True, populate_existing=True)


def lock_owned_offer(db: Session, rider_id: UUID, offer_id: UUID, user_id: UUID):
    owner = db.scalar(select(Rider.user_id).where(Rider.id == rider_id))
    if owner is None:
        raise RiderNotFoundError()
    if owner != user_id:
        raise RiderAccessDeniedError()
    ref = db.execute(select(DeliveryOffer.order_id, DeliveryOffer.rider_id)
                     .where(DeliveryOffer.id == offer_id)).one_or_none()
    if ref is None:
        raise OfferNotFoundError()
    if ref.rider_id != rider_id:
        raise OfferAccessDeniedError()
    order = lock_order(db, ref.order_id)
    rider = lock_rider(db, rider_id)
    offer = lock_offer(db, offer_id)
    if rider is None or rider.user_id != user_id:
        raise RiderAccessDeniedError()
    if offer is None:
        raise OfferNotFoundError()
    if offer.rider_id != rider_id or offer.order_id != ref.order_id:
        raise OfferAccessDeniedError()
    return order, rider, offer
