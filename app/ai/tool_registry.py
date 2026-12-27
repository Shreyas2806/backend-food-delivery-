"""No user-supplied selectors. Each instance holds only one authorized snapshot."""
import logging
from dataclasses import dataclass
from time import perf_counter
from typing import Callable

from pydantic import BaseModel, ConfigDict, ValidationError

from app.ai.intent_classifier import required_tools
from app.schemas.delay import Delay
from app.schemas.support import (DispatchResult, ETAResult, HistoryResult, LocationResult,
                                 PaymentResult, StatusResult)
from app.services.delay_service import classify_delay
from app.services.support_data import Facts

log = logging.getLogger(__name__)


class ToolError(ValueError):
    pass


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Tool:
    description: str
    output: type[BaseModel]
    read: Callable[[Facts], BaseModel]


def get_delay_reason(f: Facts) -> Delay:
    return classify_delay(f.status, f.payment, f.location, f.dispatch, f.now)


TOOLS = {
    "get_order_status": Tool("Current stage, payment state, assignment and timestamps.", StatusResult,
                             lambda f: f.status),
    "get_payment_status": Tool("Recorded payment status, amount and confirmation time.", PaymentResult,
                               lambda f: f.payment),
    "get_rider_location": Tool("Verified presence, last update and remaining distance. No coordinates.",
                               LocationResult, lambda f: f.location),
    "get_delivery_eta": Tool("Tracking estimate based on fresh location or null.", ETAResult, lambda f: f.eta),
    "get_order_history": Tool("Recorded status transitions and elapsed minutes.", HistoryResult, lambda f: f.history),
    "get_dispatch_status": Tool("Assignment, offer counts and waiting time.", DispatchResult, lambda f: f.dispatch),
    "get_delay_reason": Tool("Current delay assessment based on stage thresholds and evidence.", Delay, get_delay_reason),
}


class Registry:
    def __init__(self, intent, facts, request_id):
        self.names = required_tools(intent)
        self.facts = facts
        self.request_id = request_id
        self.results = {}

    def definitions(self):
        return [{"type": "function", "function": {
            "name": name, "description": TOOLS[name].description, "parameters": NoArgs.model_json_schema(),
        }} for name in self.names]

    def call(self, name, arguments="{}"):
        if name not in self.names:
            raise ToolError("UNKNOWN_TOOL")
        try:
            NoArgs.model_validate_json(arguments)
        except (ValidationError, TypeError) as exc:
            raise ToolError("INVALID_TOOL_ARGUMENTS") from exc
        if name not in self.results:
            started = perf_counter()
            tool = TOOLS[name]
            try:
                self.results[name] = tool.output.model_validate(tool.read(self.facts))
            except Exception as exc:
                raise ToolError("TOOL_EXECUTION_FAILED") from exc
            log.info("support_tool request_id=%s tool=%s duration_ms=%.3f", self.request_id, name,
                     (perf_counter() - started) * 1000)
        return self.results[name]

    def complete(self):
        for name in self.names:
            self.call(name)
        return self.results

    def sanitized(self, name):
        # The model needs only enough detail to choose a supported response layout.
        fields = {
            "get_order_status": {"status", "payment_status", "rider_assigned"},
            "get_payment_status": {"payment_status"},
            "get_rider_location": {"is_online", "rider_assigned"},
            "get_delivery_eta": {"eta_minutes", "distance_km", "location_fresh"},
            "get_order_history": {"history": {"__all__": {"status"}}},
            "get_dispatch_status": {"dispatch_state"},
            "get_delay_reason": {"delay_detected", "delay_reason", "severity"},
        }
        return self.results[name].model_dump(mode="json", include=fields[name])
