from decimal import Decimal
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.core.config import settings
from app.models.order import OrderStatus, PaymentStatus
from app.schemas.delay import Delay, Reason


class Intent(str, Enum):
    ORDER_STATUS = "ORDER_STATUS"
    DELIVERY_ETA = "DELIVERY_ETA"
    DELAY_REASON = "DELAY_REASON"
    RIDER_STATUS = "RIDER_STATUS"
    PAYMENT_STATUS = "PAYMENT_STATUS"
    RESTAURANT_STATUS = "RESTAURANT_STATUS"
    ORDER_CANCELLATION_STATUS = "ORDER_CANCELLATION_STATUS"
    ORDER_HISTORY = "ORDER_HISTORY"
    UNSUPPORTED = "UNSUPPORTED"


class SupportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    order_id: UUID
    question: str = Field(min_length=1, max_length=settings.support_max_question_length,
                          examples=["Where is my order?", "Why is my order late?"])


class StatusResult(BaseModel):
    status: OrderStatus
    payment_status: PaymentStatus
    rider_assigned: bool
    created_at: AwareDatetime
    accepted_at: AwareDatetime | None
    ready_at: AwareDatetime | None
    assigned_at: AwareDatetime | None
    picked_up_at: AwareDatetime | None
    delivered_at: AwareDatetime | None
    cancelled_at: AwareDatetime | None


class PaymentResult(BaseModel):
    payment_status: PaymentStatus
    amount: Decimal
    paid_at: AwareDatetime | None


class LocationResult(BaseModel):
    rider_assigned: bool
    is_online: bool | None = None
    distance_km: float | None = None
    last_location_at: AwareDatetime | None = None


class ETAResult(BaseModel):
    eta_minutes: int | None
    distance_km: float | None
    estimated_arrival_at: AwareDatetime | None
    location_fresh: bool


class HistoryItem(BaseModel):
    status: OrderStatus
    time: AwareDatetime


class HistoryResult(BaseModel):
    history: list[HistoryItem]
    durations_minutes: dict[str, float | None]


class DispatchResult(BaseModel):
    rider_assigned: bool
    pending_offers: int = 0
    expired_offers: int = 0
    rejected_offers: int = 0
    accepted_offers: int = 0
    waiting_minutes: float | None = None
    dispatch_state: str
    eligible_riders_available: bool | None = None
    dispatch_backlog: bool = False


class SupportResponse(BaseModel):
    order_id: UUID
    question: str
    answer: str
    intent: Intent
    status: OrderStatus
    payment_status: PaymentStatus
    rider_assigned: bool
    is_rider_online: bool | None = None
    eta_minutes: int | None = None
    distance_km: float | None = None
    delay_reason: Reason | None = None
    delay: Delay | None = None
    grounded: bool
    response_source: Literal["LLM_TOOLS", "DETERMINISTIC_FALLBACK", "UNSUPPORTED"]
    tools_used: list[str]
    history: list[HistoryItem] | None = None
