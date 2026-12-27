from uuid import UUID

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import RiderAccessDeniedError, RiderNotFoundError
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.location_service import is_rider_online
from app.services.capacity_service import count_active_pending_offers
from app.services.dispatch_locks import db_now


def get_rider_availability(
    db: Session,
    redis_client: redis.Redis,
    rider_id: UUID,
    current_user: User,
) -> dict:
    rider = db.scalar(select(Rider).where(Rider.id == rider_id))
    if rider is None:
        raise RiderNotFoundError()
    if current_user.role != UserRole.ADMIN and rider.user_id != current_user.id:
        raise RiderAccessDeniedError()

    user = db.scalar(select(User).where(User.id == rider.user_id))
    online = is_rider_online(redis_client, rider.id)
    pending = count_active_pending_offers(db, rider.id, db_now(db))
    remaining = max(0, rider.capacity - rider.active_orders - pending)
    eligible = bool(online and user and user.is_active and rider.is_available and remaining > 0)

    return {
        "rider_id": rider.id,
        "is_online": online,
        "is_available": rider.is_available,
        "capacity": rider.capacity,
        "active_orders": rider.active_orders,
        "remaining_capacity": remaining,
        "eligible_for_dispatch": eligible,
    }


def update_rider_availability(
    db: Session,
    redis_client: redis.Redis,
    rider_id: UUID,
    current_user: User,
    is_available: bool,
) -> dict:
    rider = db.scalar(select(Rider).where(Rider.id == rider_id))
    if rider is None:
        raise RiderNotFoundError()
    if rider.user_id != current_user.id:
        raise RiderAccessDeniedError("Only the owning rider can update operational availability")

    rider.is_available = is_available
    db.commit()
    db.refresh(rider)

    online = is_rider_online(redis_client, rider.id)
    pending = count_active_pending_offers(db, rider.id, db_now(db))
    remaining = max(0, rider.capacity - rider.active_orders - pending)
    eligible = bool(online and current_user.is_active and rider.is_available and remaining > 0)

    return {
        "rider_id": rider.id,
        "is_online": online,
        "is_available": rider.is_available,
        "capacity": rider.capacity,
        "active_orders": rider.active_orders,
        "remaining_capacity": remaining,
        "eligible_for_dispatch": eligible,
    }
