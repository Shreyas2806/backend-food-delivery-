import math
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

REDIS_GEO_MAX_LAT = 85.05112878


class RiderLocationRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"lat": 12.9716, "lng": 77.5946}},
    )

    lat: float
    lng: float

    @field_validator("lat", "lng", mode="before")
    @classmethod
    def reject_bool_and_non_finite(cls, value):
        if isinstance(value, bool):
            raise ValueError("Coordinate must be a number, not a boolean")
        if isinstance(value, (int, float)) and not math.isfinite(float(value)):
            raise ValueError("Coordinate must be finite")
        return value

    @field_validator("lat")
    @classmethod
    def validate_latitude(cls, value: float) -> float:
        if not math.isfinite(value) or value < -REDIS_GEO_MAX_LAT or value > REDIS_GEO_MAX_LAT:
            raise ValueError(f"Latitude must be between -{REDIS_GEO_MAX_LAT} and {REDIS_GEO_MAX_LAT}")
        return float(value)

    @field_validator("lng")
    @classmethod
    def validate_longitude(cls, value: float) -> float:
        if not math.isfinite(value) or value < -180.0 or value > 180.0:
            raise ValueError("Longitude must be between -180 and 180")
        return float(value)


class RiderLocationResponse(BaseModel):
    rider_id: UUID
    lat: float
    lng: float
    is_online: bool
    last_seen: datetime
    message: str = "Location updated successfully"


class RiderLocationViewResponse(BaseModel):
    rider_id: UUID
    lat: float
    lng: float
    is_online: bool
    last_seen: datetime


class NearbyRiderResponse(BaseModel):
    rider_id: UUID
    distance_km: float
    capacity: int
    active_orders: int
    remaining_capacity: int
    is_online: bool
    is_available: bool


class AdminNearbyRiderItem(BaseModel):
    id: UUID
    distance_km: float
    capacity: int
    active_orders: int
    remaining_capacity: int


class SearchLocation(BaseModel):
    lat: float
    lng: float


class AdminNearbyRidersResponse(BaseModel):
    search_location: SearchLocation
    radius_km: float
    count: int
    riders: list[AdminNearbyRiderItem]


class RiderAvailabilityResponse(BaseModel):
    rider_id: UUID
    is_online: bool
    is_available: bool
    capacity: int
    active_orders: int
    remaining_capacity: int
    eligible_for_dispatch: bool


class RiderAvailabilityUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"is_available": False}})

    is_available: bool


class RiderLocationEvent(BaseModel):
    event: str = "rider.location.updated"
    rider_id: UUID
    lat: float
    lng: float
    timestamp: datetime
