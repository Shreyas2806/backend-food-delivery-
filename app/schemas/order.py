import math
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.order import OrderStatus, PaymentStatus
from app.schemas.menu import Money


class DeliveryLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

    @field_validator("lat", "lng")
    @classmethod
    def validate_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Coordinate must be a finite number")
        return value


class OrderItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    menu_item_id: UUID
    quantity: int = Field(ge=1, le=50)


class CreateOrderRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "restaurant_id": "11111111-1111-1111-1111-111111111111",
                "items": [
                    {"menu_item_id": "22222222-2222-2222-2222-222222222222", "quantity": 2},
                    {"menu_item_id": "33333333-3333-3333-3333-333333333333", "quantity": 1},
                ],
                "delivery_location": {"lat": 12.9716, "lng": 77.5946},
                "delivery_address": "Electronic City, Bengaluru",
            }
        },
    )

    restaurant_id: UUID
    items: list[OrderItemRequest] = Field(min_length=1, max_length=100)
    delivery_location: DeliveryLocation
    delivery_address: str | None = Field(default=None, max_length=500)


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    menu_item_id: UUID
    item_name: str
    quantity: int
    unit_price: Money
    subtotal: Money


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    rider_id: UUID | None
    status: OrderStatus
    payment_status: PaymentStatus
    total: Money
    delivery_location: DeliveryLocation
    delivery_address: str | None = None
    cancellation_reason: str | None = None
    items: list[OrderItemResponse]
    created_at: datetime
    updated_at: datetime
    accepted_at: datetime | None = None
    ready_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None


class OrderStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"status": "ACCEPTED"}},
    )

    status: OrderStatus
    reason: str | None = Field(default=None, max_length=500)


class OrderStatusUpdateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: OrderStatus
    payment_status: PaymentStatus
    total: Money
    updated_at: datetime
    cancellation_reason: str | None = None


class OrderStatusHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    previous_status: OrderStatus | None
    new_status: OrderStatus
    changed_by: UUID
    reason: str | None = None
    changed_at: datetime


class OrderStatusHistoryResponse(BaseModel):
    order_id: UUID
    history: list[OrderStatusHistoryItem]
