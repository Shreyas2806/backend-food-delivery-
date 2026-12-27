from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.delivery_offer import OfferStatus
from app.models.order import OrderStatus


class RiderOfferItem(BaseModel):
    offer_id: UUID
    order_id: UUID


class RiderOffersResponse(BaseModel):
    offers: list[RiderOfferItem]


class OfferAcceptResponse(BaseModel):
    message: str = "Order assigned successfully"
    offer_id: UUID
    order_id: UUID
    rider_id: UUID
    offer_status: OfferStatus
    order_status: OrderStatus
    active_orders: int
    capacity: int


class OfferRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class OfferRejectResponse(BaseModel):
    offer_id: UUID
    order_id: UUID
    status: OfferStatus
    message: str = "Offer rejected successfully"
