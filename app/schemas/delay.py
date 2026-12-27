from enum import Enum
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.order import OrderStatus


class Reason(str, Enum):
    NO_DELAY = "NO_DELAY"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    RESTAURANT_ACCEPTANCE_DELAY = "RESTAURANT_ACCEPTANCE_DELAY"
    RESTAURANT_PREPARATION_DELAY = "RESTAURANT_PREPARATION_DELAY"
    RIDER_UNAVAILABLE = "RIDER_UNAVAILABLE"
    OFFER_TIMEOUT = "OFFER_TIMEOUT"
    RIDER_REJECTION = "RIDER_REJECTION"
    RIDER_PICKUP_DELAY = "RIDER_PICKUP_DELAY"
    RIDER_OFFLINE = "RIDER_OFFLINE"
    DELIVERY_DELAY = "DELIVERY_DELAY"
    DISPATCH_DELAY = "DISPATCH_DELAY"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Severity(str, Enum):
    NONE = "NONE"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    UNKNOWN = "UNKNOWN"


class Delay(BaseModel):
    delay_detected: bool | None
    delay_reason: Reason
    severity: Severity
    stage_elapsed_minutes: float | None = None
    delay_minutes: float | None = None
    evidence: list[str] = Field(default_factory=list)


class DelayRow(Delay):
    order_id: UUID
    status: OrderStatus


class DelayPage(BaseModel):
    total: int
    page: int
    page_size: int
    orders: list[DelayRow]


class DelaySummary(BaseModel):
    total_active_orders: int
    total_delayed_orders: int
    delay_percentage: float
    breakdown: dict[Reason, int]
    unknown_timing_orders: int
