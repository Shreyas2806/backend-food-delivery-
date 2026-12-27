import redis
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.dependencies import require_roles
from app.services.capacity_service import reserved_slots
from app.core.redis import get_redis, rider_online_key
from app.database import get_db
from app.models.delivery_offer import DeliveryOffer, OfferStatus
from app.models.dispatch_outbox import DispatchOutbox, OutboxStatus
from app.models.order import Order, OrderStatus
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.schemas.dispatch import DispatchStatsResponse

router = APIRouter(prefix="/api/admin/dispatch", tags=["Dispatch Monitoring"])


@router.get(
    "/stats",
    response_model=DispatchStatsResponse,
    summary="Get dispatch monitoring statistics",
    description="Admin-only real-time dispatch metrics from PostgreSQL and Redis.",
)
def get_dispatch_stats(
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    _ = current_user
    ready_unassigned = db.scalar(
        select(func.count(Order.id)).where(Order.status == OrderStatus.READY, Order.rider_id.is_(None))
    )
    pending_offers = db.scalar(select(func.count(DeliveryOffer.id)).where(
        DeliveryOffer.status == OfferStatus.PENDING, DeliveryOffer.expires_at > func.statement_timestamp()
    ))
    accepted_offers = db.scalar(select(func.count(DeliveryOffer.id)).where(DeliveryOffer.status == OfferStatus.ACCEPTED))
    expired_offers = db.scalar(select(func.count(DeliveryOffer.id)).where(DeliveryOffer.status == OfferStatus.EXPIRED))
    rejected_offers = db.scalar(select(func.count(DeliveryOffer.id)).where(DeliveryOffer.status == OfferStatus.REJECTED))

    pending_outbox = db.scalar(
        select(func.count(DispatchOutbox.id)).where(
            DispatchOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.PROCESSING])
        )
    )
    failed_outbox = db.scalar(select(func.count(DispatchOutbox.id)).where(DispatchOutbox.status == OutboxStatus.FAILED))

    rider_rows = db.execute(
        select(Rider.id, Rider.is_available, Rider.active_orders, Rider.capacity, reserved_slots().label("reserved"))
        .join(User, Rider.user_id == User.id)
        .where(User.is_active.is_(True))
    ).all()

    available_riders = 0
    offline_riders = 0
    if rider_rows:
        online_flags = redis_client.mget([rider_online_key(row.id) for row in rider_rows])
        for row, flag in zip(rider_rows, online_flags):
            if flag is None:
                offline_riders += 1
            elif row.is_available and row.active_orders + row.reserved < row.capacity:
                available_riders += 1

    return {
        "ready_unassigned_orders": int(ready_unassigned or 0),
        "pending_offers": int(pending_offers or 0),
        "accepted_offers": int(accepted_offers or 0),
        "expired_offers": int(expired_offers or 0),
        "rejected_offers": int(rejected_offers or 0),
        "available_riders": available_riders,
        "offline_riders": offline_riders,
        "pending_outbox_events": int(pending_outbox or 0),
        "failed_dispatch_events": int(failed_outbox or 0),
    }
