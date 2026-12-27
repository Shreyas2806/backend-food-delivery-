from pydantic import BaseModel


class DispatchStatsResponse(BaseModel):
    ready_unassigned_orders: int
    pending_offers: int
    accepted_offers: int
    expired_offers: int
    rejected_offers: int
    available_riders: int
    offline_riders: int
    pending_outbox_events: int
    failed_dispatch_events: int
