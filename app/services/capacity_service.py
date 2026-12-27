from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.delivery_offer import DeliveryOffer, OfferStatus
from app.models.rider import Rider


def reserved_slots():
    """Correlated count using the rider/status/expiry index, usable in a bulk query."""
    return (
        select(func.count(DeliveryOffer.id))
        .where(
            DeliveryOffer.rider_id == Rider.id,
            DeliveryOffer.status == OfferStatus.PENDING,
            DeliveryOffer.expires_at > func.statement_timestamp(),
        )
        .correlate(Rider)
        .scalar_subquery()
    )


def count_active_pending_offers(db: Session, rider_id: UUID, now: datetime) -> int:
    count = db.scalar(
        select(func.count(DeliveryOffer.id)).where(
            DeliveryOffer.rider_id == rider_id,
            DeliveryOffer.status == OfferStatus.PENDING,
            DeliveryOffer.expires_at > now,
        )
    )
    return int(count or 0)


def has_available_offer_capacity(db: Session, rider: Rider, now: datetime) -> bool:
    pending_reservations = count_active_pending_offers(db, rider.id, now)
    return (rider.active_orders + pending_reservations) < rider.capacity
