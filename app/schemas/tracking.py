from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.models.order import OrderStatus
from app.schemas.location import RiderLocationRequest


class LocationSample(RiderLocationRequest):
    rider_id: UUID
    timestamp: AwareDatetime
    event: Literal["rider.location.updated"]


class OrderNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: UUID
    status: OrderStatus
    rider_id: UUID | None
    timestamp: AwareDatetime


class TrackingSnapshot(OrderNotice):
    tracking_stage: str
    location: RiderLocationRequest | None = None
    distance_km: float | None = None
    eta_minutes: int | None = None
    estimated_arrival_at: AwareDatetime | None = None
    is_rider_online: bool | None = None
    last_location_at: AwareDatetime | None = None
    message: str | None = None
