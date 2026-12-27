import logging
from time import perf_counter
from uuid import uuid4

from openai import APIStatusError, APITimeoutError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.ai.agent import choose_plan
from app.ai.fallback import render
from app.ai.tool_registry import Registry, ToolError
from app.core.config import settings
from app.core.metrics import metric
from app.core.exceptions import AppError
from app.schemas.support import Intent, SupportResponse
from app.services.grounding_service import validate_plan
from app.services.support_data import read_support

log = logging.getLogger(__name__)


def failure_category(error):
    if isinstance(error, ToolError):
        return str(error)
    if isinstance(error, (APITimeoutError, TimeoutError)):
        return "LLM_TIMEOUT"
    if isinstance(error, APIStatusError):
        return f"LLM_HTTP_{error.status_code}"
    return "LLM_RESPONSE_INVALID"


async def snapshot(credentials, body, request_id, scope=None):
    start = perf_counter()
    try:
        intent, facts = await run_in_threadpool(read_support, credentials, body, scope)
    except SQLAlchemyError as exc:
        raise AppError("ORDER_DATA_UNAVAILABLE", "Order data is temporarily unavailable", 503) from exc
    log.info("support_snapshot request_id=%s duration_ms=%.2f refresh=%s", request_id,
             (perf_counter() - start) * 1000, scope is not None)
    return intent, Registry(intent, facts, request_id)


async def ask(credentials, body, client):
    start, request_id = perf_counter(), uuid4()
    intent, registry = await snapshot(credentials, body, request_id)
    if not settings.ai_support_enabled:
        raise AppError("SUPPORT_UNAVAILABLE", "Support is disabled", 503)
    plan, usage, llm_ms, failure = None, {}, 0, None
    if intent != Intent.UNSUPPORTED:
        if client is None:
            failure = "PROVIDER_UNCONFIGURED"
        else:
            before = perf_counter()
            try:
                plan = await choose_plan(client, intent, registry, usage)
            except Exception as exc:
                # The SDK may attach entire headers, raw provider output and the prompt.
                failure = failure_category(exc)
            llm_ms = (perf_counter() - before) * 1000
            intent, registry = await snapshot(credentials, body, request_id, registry.facts.scope)
    try:
        tools = registry.complete()
    except ToolError as exc:
        raise AppError("TOOL_EXECUTION_FAILED", "Verified order details are unavailable", 503) from exc
    if plan:
        try:
            validate_plan(plan.model_dump_json(), intent, tools)
        except ToolError:
            plan, failure = None, "GROUNDING_VALIDATION_FAILED"
    if failure and not settings.support_fallback_enabled:
        log.warning("support_unavailable request_id=%s category=%s", request_id, failure)
        raise AppError("SUPPORT_UNAVAILABLE", "Support is temporarily unavailable", 503)
    source = ("UNSUPPORTED" if intent == Intent.UNSUPPORTED else
              "LLM_TOOLS" if plan else "DETERMINISTIC_FALLBACK")
    order, eta = tools["get_order_status"], tools.get("get_delivery_eta")
    location, delay, history = tools.get("get_rider_location"), tools.get("get_delay_reason"), tools.get("get_order_history")
    result = SupportResponse(
        order_id=registry.facts.scope.order_id, question=body.question, answer=render(intent, tools, plan),
        intent=intent, status=order.status, payment_status=order.payment_status, rider_assigned=order.rider_assigned,
        is_rider_online=location.is_online if location else None, eta_minutes=eta.eta_minutes if eta else None,
        distance_km=eta.distance_km if eta else None, delay_reason=delay.delay_reason if delay else None,
        delay=delay, grounded=True, response_source=source, tools_used=list(tools),
        history=history.history if history else None)
    metric("support", provider_ms=llm_ms, fallback=int(source == "DETERMINISTIC_FALLBACK"),
           category=failure, source=source)
    log.info("support request_id=%s intent=%s tools=%s llm_ms=%.2f total_ms=%.2f source=%s "
             "grounded=%s delay=%s provider_error=%s tokens=%s", request_id, intent.value, result.tools_used,
             llm_ms, (perf_counter() - start) * 1000, source, result.grounded, result.delay_reason, failure,
             usage.get("tokens"))
    return result
