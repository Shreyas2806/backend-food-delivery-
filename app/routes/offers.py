from uuid import UUID

import redis
from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from app.core.dependencies import require_roles
from app.core.redis import get_redis
from app.database import get_db
from app.models.user import User, UserRole
from app.schemas.offer import (
    OfferAcceptResponse,
    OfferRejectRequest,
    OfferRejectResponse,
    RiderOffersResponse,
)
from app.services.assignment_service import accept_rider_offer
from app.services.offer_service import list_rider_offers, reject_rider_offer

router = APIRouter(prefix="/api/riders/{rider_id}/offers", tags=["Rider Offers"])


@router.get(
    "",
    response_model=RiderOffersResponse,
    summary="List pending delivery offers for rider",
    description="Return unexpired PENDING delivery offers for the authenticated rider (`riders.id`).",
)
def get_rider_offers(
    rider_id: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
):
    offers = list_rider_offers(db, rider_id, current_user)
    return {"offers": offers}


@router.post(
    "/{offer_id}/accept",
    response_model=OfferAcceptResponse,
    responses={
        403: {"description": "Offer belongs to another rider"},
        404: {"description": "Offer or rider not found"},
        409: {"description": "Offer expired, already assigned, rider offline, or capacity exceeded"},
    },
    summary="Accept a delivery offer",
    description=(
        "Atomically accept a PENDING delivery offer, assign `order.rider_id`, and increment `rider.active_orders`. "
        "Offers expire after 30 seconds. Late acceptance returns 409. Order status remains `READY` until `PICKED_UP`. Duplicate acceptance by the same rider is idempotent."
    ),
)
def accept_offer(
    rider_id: UUID,
    offer_id: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    return accept_rider_offer(db, redis_client, rider_id, offer_id, current_user)


@router.post(
    "/{offer_id}/reject",
    response_model=OfferRejectResponse,
    summary="Reject a delivery offer",
    description="Mark a PENDING delivery offer as REJECTED and enqueue asynchronous redispatch via outbox.",
)
def reject_offer(
    rider_id: UUID,
    offer_id: UUID,
    payload: OfferRejectRequest | None = Body(default=None),
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
):
    _ = payload
    return reject_rider_offer(db, rider_id, offer_id, current_user)
