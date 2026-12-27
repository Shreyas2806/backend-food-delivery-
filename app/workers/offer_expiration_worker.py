from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.database import SessionLocal
from app.models import DeliveryOffer, OfferStatus
from app.services.offer_service import expire_offer


def expire_pending_offers(db: Session, batch_size: int = 100) -> int:
    rows = db.execute(
        select(DeliveryOffer.order_id, DeliveryOffer.rider_id, DeliveryOffer.id)
        .where(DeliveryOffer.status == OfferStatus.PENDING,
               DeliveryOffer.expires_at <= func.statement_timestamp())
        .order_by(DeliveryOffer.expires_at, DeliveryOffer.id).limit(batch_size)
    ).all()
    return sum(expire_offer(db, *row) for row in rows)


@celery_app.task(name="app.workers.offer_expiration_worker.expire_offers_task", acks_late=True)
def expire_offers_task() -> int:
    with SessionLocal() as db:
        return expire_pending_offers(db)
