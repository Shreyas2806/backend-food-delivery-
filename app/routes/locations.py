from uuid import UUID

import redis
from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.dependencies import require_roles
from app.core.redis import get_redis
from app.database import get_db
from app.models.user import User, UserRole
from app.schemas.location import (
    AdminNearbyRidersResponse,
    RiderAvailabilityResponse,
    RiderAvailabilityUpdateRequest,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderLocationViewResponse,
)
from app.services.geo_service import find_nearest_available_riders
from app.services.location_service import get_rider_location_for_actor, update_rider_location
from app.services.rider_availability_service import get_rider_availability, update_rider_availability

router = APIRouter()


@router.post(
    "/api/riders/{rider_id}/location",
    response_model=RiderLocationResponse,
    tags=["Rider Locations"],
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Rider can only update their own location"},
        404: {"description": "Rider profile not found"},
        422: {"description": "Invalid coordinates"},
        503: {"description": "Redis service unavailable"},
    },
    summary="Update rider GPS location",
    description=(
        "Ingest a rider's GPS ping (expected every ~5 seconds). Atomically updates Redis GEO (`tomato:riders:geo`), "
        "refreshes the 60-second online TTL (`tomato:rider:{id}:online`), updates metadata and last-seen index, "
        "and publishes a live location event to Redis Pub/Sub."
    ),
)
def post_rider_location(
    payload: RiderLocationRequest,
    rider_id: UUID = Path(..., description="Rider profile UUID (`riders.id`)"),
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    return update_rider_location(db, redis_client, rider_id, current_user, payload)


@router.get(
    "/api/riders/{rider_id}/location",
    response_model=RiderLocationViewResponse,
    tags=["Rider Locations"],
    responses={
        403: {"description": "Access denied"},
        404: {"description": "Rider or live location not found"},
        503: {"description": "Redis service unavailable"},
    },
    summary="Get current rider location",
    description="Retrieve a rider's live location if online (within 60s TTL). Accessible to the owning RIDER or ADMIN.",
)
def get_rider_location(
    rider_id: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    return get_rider_location_for_actor(db, redis_client, rider_id, current_user)


@router.get(
    "/api/riders/{rider_id}/availability",
    response_model=RiderAvailabilityResponse,
    tags=["Rider Availability"],
    summary="Get rider availability and capacity",
    description="Return combined Redis online presence and PostgreSQL operational availability/capacity.",
)
def get_availability(
    rider_id: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    return get_rider_availability(db, redis_client, rider_id, current_user)


@router.patch(
    "/api/riders/{rider_id}/availability",
    response_model=RiderAvailabilityResponse,
    tags=["Rider Availability"],
    summary="Update rider operational availability",
    description="Allow a rider to toggle `is_available` without affecting existing active orders or online TTL.",
)
def patch_availability(
    rider_id: UUID,
    payload: RiderAvailabilityUpdateRequest,
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    return update_rider_availability(db, redis_client, rider_id, current_user, payload.is_available)


@router.get(
    "/api/admin/riders/nearby",
    response_model=AdminNearbyRidersResponse,
    tags=["Admin Monitoring"],
    summary="Search nearest available riders",
    description=(
        "Admin-only geographical search using Redis GEOSEARCH (distance in km) combined with "
        "60s online TTL filtering and PostgreSQL capacity/availability checks."
    ),
)
def admin_nearby_riders(
    lat: float = Query(..., description="Search center latitude"),
    lng: float = Query(..., description="Search center longitude"),
    radius_km: float = Query(default=settings.rider_search_radius_km, description="Search radius in km"),
    limit: int = Query(default=settings.rider_search_limit, description="Maximum number of riders to return"),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    riders = find_nearest_available_riders(
        db=db,
        redis_client=redis_client,
        latitude=lat,
        longitude=lng,
        radius_km=radius_km,
        limit=limit,
    )
    return {
        "search_location": {"lat": lat, "lng": lng},
        "radius_km": radius_km,
        "count": len(riders),
        "riders": [
            {
                "id": r["rider_id"],
                "distance_km": r["distance_km"],
                "capacity": r["capacity"],
                "active_orders": r["active_orders"],
                "remaining_capacity": r["remaining_capacity"],
            }
            for r in riders
        ],
    }
