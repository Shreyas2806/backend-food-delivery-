import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.core.exceptions import InvalidSignatureError, InvalidWebhookPayloadError
from app.core.webhook_security import (
    MAX_WEBHOOK_BODY_BYTES,
    parse_signature_header,
    validate_webhook_timestamp,
    verify_webhook_signature,
)
from app.database import SessionLocal, get_db
from app.models.user import User
from app.schemas.payment import (
    PaymentStatusResponse,
    PaymentWebhookRequest,
    PaymentWebhookResponse,
)
from app.services.payment_service import get_order_payment_status, process_payment_webhook

logger = logging.getLogger("tomato.payments")

router = APIRouter(tags=["Payments"])


def _run_webhook_in_session(raw_body: bytes, event: PaymentWebhookRequest, event_timestamp: int):
    db = SessionLocal()
    try:
        return process_payment_webhook(
            db,
            raw_body=raw_body,
            event=event,
            event_timestamp=event_timestamp,
        )
    finally:
        db.close()


@router.post(
    "/api/payments/webhook",
    response_model=PaymentWebhookResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": PaymentWebhookRequest.model_json_schema(),
                }
            },
        }
    },
    responses={
        200: {"description": "Payment processed successfully"},
        400: {"description": "Invalid payload, unsupported event type, or amount mismatch"},
        401: {"description": "Missing, invalid, or expired X-Signature"},
        404: {"description": "Order not found"},
        409: {"description": "Replayed event, conflicting event, already paid, or cancelled order"},
        422: {"description": "Schema validation error"},
    },
    summary="Process signed payment webhook",
    description=(
        "Verify `X-Signature: t=<unix_seconds>,v1=<hex_signature>` using HMAC-SHA256 over "
        "`<timestamp>.<raw_request_body>`, validate timestamp freshness, and idempotently process "
        "`payment.succeeded` events. Does not require a user JWT. Monetary amount is in the same units as `order.total`."
    ),
)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(
        default=None,
        alias="X-Signature",
        description="HMAC-SHA256 signature header in format: t=<unix_seconds>,v1=<hex_signature>",
    ),
):
    raw_body = await request.body()
    if len(raw_body) > MAX_WEBHOOK_BODY_BYTES:
        raise InvalidWebhookPayloadError("Webhook payload exceeds maximum allowed size")

    logger.info("PAYMENT_WEBHOOK_RECEIVED body_bytes=%d", len(raw_body))

    timestamp_str, event_timestamp, signature_hex = parse_signature_header(x_signature)
    if not verify_webhook_signature(raw_body, timestamp_str, signature_hex, settings.payment_webhook_secret):
        logger.warning("PAYMENT_SIGNATURE_REJECTED")
        raise InvalidSignatureError()

    validate_webhook_timestamp(event_timestamp, settings.payment_webhook_tolerance_seconds)
    logger.info("PAYMENT_SIGNATURE_VERIFIED timestamp=%d", event_timestamp)

    try:
        parsed_json = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidWebhookPayloadError("Malformed JSON webhook body") from exc

    if not isinstance(parsed_json, dict):
        raise InvalidWebhookPayloadError("Webhook payload must be a JSON object")

    try:
        event = PaymentWebhookRequest.model_validate(parsed_json)
    except ValidationError as exc:
        raise InvalidWebhookPayloadError("Webhook payload failed schema validation") from exc

    payment = await run_in_threadpool(_run_webhook_in_session, raw_body, event, event_timestamp)
    return PaymentWebhookResponse(
        status="success",
        message="Payment processed successfully",
        event_id=payment.event_id,
        order_id=payment.order_id,
        payment_status=payment.status,
        amount=payment.amount,
    )


@router.get(
    "/api/orders/{order_id}/payment",
    response_model=PaymentStatusResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Access denied"},
        404: {"description": "Order not found"},
    },
    summary="Get order payment status",
    description=(
        "Retrieve payment status for an order. Accessible to the owning CUSTOMER, "
        "the owning RESTAURANT, and ADMIN. Denied for RIDER accounts."
    ),
)
def get_payment_status(
    order_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_order_payment_status(db, order_id, current_user)
