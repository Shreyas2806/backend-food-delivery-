from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from app.ai.tool_registry import ToolError
from app.models import OrderStatus
from app.schemas.support import Intent


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Intent
    status: OrderStatus
    style: Literal["STATUS_FIRST", "ANSWER_FIRST"]
    include_distance: StrictBool


def validate_plan(raw, intent, tools):
    try:
        plan = Plan.model_validate_json(raw)
    except (ValidationError, TypeError) as exc:
        raise ToolError("GROUNDING_VALIDATION_FAILED") from exc
    eta = tools.get("get_delivery_eta")
    if (plan.intent != intent or plan.status != tools["get_order_status"].status
            or (plan.include_distance and (not eta or not eta.location_fresh
                                           or eta.distance_km is None or eta.eta_minutes is None))):
        raise ToolError("GROUNDING_VALIDATION_FAILED")
    return plan
