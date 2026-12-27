import math
from datetime import datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.order import PaymentStatus
from app.schemas.menu import Money


class PaymentEventData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID
    amount: Decimal

    @field_validator("amount", mode="before")
    @classmethod
    def validate_amount_input(cls, value):
        if isinstance(value, bool):
            raise ValueError("Amount must be a numeric value, not a boolean")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Amount must be a finite number")
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValueError("Amount must be a valid decimal number") from exc
        if not dec.is_finite():
            raise ValueError("Amount must be a finite number")
        if dec <= Decimal("0"):
            raise ValueError("Amount must be positive")
        if dec.as_tuple().exponent < -2:
            raise ValueError("Amount cannot have more than 2 decimal places")
        if dec > Decimal("9999999999.99"):
            raise ValueError("Amount exceeds maximum allowed limit")
        return dec.quantize(Decimal("0.01"))


class PaymentWebhookRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": "evt_123456",
                "type": "payment.succeeded",
                "data": {
                    "order_id": "11111111-1111-1111-1111-111111111111",
                    "amount": 550.00,
                },
            }
        }
    )

    id: str = Field(min_length=1, max_length=255)
    type: str = Field(min_length=1, max_length=100)
    data: PaymentEventData

    @field_validator("id", "type")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be empty")
        return cleaned


class PaymentWebhookResponse(BaseModel):
    status: str = "success"
    message: str = "Payment processed successfully"
    event_id: str
    order_id: UUID
    payment_status: PaymentStatus
    amount: Money


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: UUID
    event_id: str
    event_type: str
    provider: str
    amount: Money
    status: PaymentStatus
    paid_at: datetime | None = None
    created_at: datetime


class PaymentStatusResponse(BaseModel):
    order_id: UUID
    payment_status: PaymentStatus
    amount: Money
    provider: str
    paid_at: datetime | None = None
