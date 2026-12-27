import logging
import time
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    InvalidOrderStateError,
    OrderCancelledError,
    OrderNotFoundError,
    PaymentAccessDeniedError,
    PaymentAlreadyProcessedError,
    PaymentAmountMismatchError,
    PaymentEventConflictError,
    PaymentEventReplayedError,
    UnsupportedEventTypeError,
)
from app.core.webhook_security import compute_payload_hash
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.payment import Payment
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole
from app.schemas.payment import PaymentWebhookRequest

logger = logging.getLogger("tomato.payments")

SUPPORTED_EVENT_TYPES = {"payment.succeeded"}


def _log_payment_event(event_name: str, **fields) -> None:
    safe_fields = {k: str(v).replace("\n", " ").replace("\r", " ") for k, v in fields.items() if v is not None}
    logger.info("%s %s", event_name, safe_fields)


def _check_existing_event(
    db: Session,
    event: PaymentWebhookRequest,
    payload_hash: str,
) -> None:
    existing = db.scalar(select(Payment).where(Payment.event_id == event.id))
    if existing is None:
        return
    if (
        existing.order_id != event.data.order_id
        or Decimal(existing.amount).quantize(Decimal("0.01")) != event.data.amount
        or existing.payload_hash != payload_hash
    ):
        _log_payment_event(
            "PAYMENT_REPLAY_REJECTED",
            event_id=event.id,
            order_id=event.data.order_id,
            error_code="PAYMENT_EVENT_CONFLICT",
        )
        raise PaymentEventConflictError()
    _log_payment_event(
        "PAYMENT_REPLAY_REJECTED",
        event_id=event.id,
        order_id=event.data.order_id,
        error_code="PAYMENT_EVENT_REPLAYED",
    )
    raise PaymentEventReplayedError()


def _is_unique_violation(exc: IntegrityError, constraint_name: str) -> bool:
    orig = exc.orig
    pgcode = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    diag_constraint = getattr(diag, "constraint_name", None) if diag else None
    if diag_constraint == constraint_name:
        return True
    return pgcode == "23505" and constraint_name in str(orig)


def process_payment_webhook(
    db: Session,
    *,
    raw_body: bytes,
    event: PaymentWebhookRequest,
    event_timestamp: int,
) -> Payment:
    started_at = time.monotonic()
    if event.type not in SUPPORTED_EVENT_TYPES:
        raise UnsupportedEventTypeError(event.type)

    payload_hash = compute_payload_hash(raw_body)
    _check_existing_event(db, event, payload_hash)

    order = db.scalar(select(Order).where(Order.id == event.data.order_id).with_for_update())
    if order is None:
        raise OrderNotFoundError()

    # Re-check after acquiring row lock in case a concurrent transaction just committed this event_id
    _check_existing_event(db, event, payload_hash)

    if order.status == OrderStatus.CANCELLED:
        now = datetime.now(timezone.utc)
        reconciliation_record = Payment(
            order_id=order.id,
            event_id=event.id,
            event_type=event.type,
            provider=settings.payment_provider,
            amount=event.data.amount,
            status=PaymentStatus.FAILED,
            event_timestamp=event_timestamp,
            payload_hash=payload_hash,
            needs_reconciliation=True,
            paid_at=None,
            created_at=now,
            updated_at=now,
        )
        try:
            db.add(reconciliation_record)
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if _is_unique_violation(exc, "uq_payments_event_id"):
                _check_existing_event(db, event, payload_hash)
            raise
        except Exception:
            db.rollback()
            raise
        _log_payment_event(
            "PAYMENT_RECONCILIATION_REQUIRED",
            event_id=event.id,
            order_id=order.id,
            reason="late_payment_for_cancelled_order",
        )
        raise OrderCancelledError()

    if order.status != OrderStatus.PLACED:
        raise InvalidOrderStateError(f"Order in status {order.status.value} cannot accept payment")

    if order.payment_status == PaymentStatus.SUCCEEDED:
        raise PaymentAlreadyProcessedError()

    expected_amount = Decimal(order.total).quantize(Decimal("0.01"))
    if expected_amount != event.data.amount:
        _log_payment_event(
            "PAYMENT_AMOUNT_MISMATCH",
            event_id=event.id,
            order_id=order.id,
            error_code="PAYMENT_AMOUNT_MISMATCH",
        )
        raise PaymentAmountMismatchError()

    now = datetime.now(timezone.utc)
    payment = Payment(
        order_id=order.id,
        event_id=event.id,
        event_type=event.type,
        provider=settings.payment_provider,
        amount=event.data.amount,
        status=PaymentStatus.SUCCEEDED,
        event_timestamp=event_timestamp,
        payload_hash=payload_hash,
        needs_reconciliation=False,
        paid_at=now,
        created_at=now,
        updated_at=now,
    )
    order.payment_status = PaymentStatus.SUCCEEDED
    order.updated_at = now

    try:
        db.add(payment)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _is_unique_violation(exc, "uq_payments_event_id"):
            _check_existing_event(db, event, payload_hash)
        if _is_unique_violation(exc, "uq_successful_payment_per_order"):
            raise PaymentAlreadyProcessedError() from exc
        _log_payment_event(
            "PAYMENT_TRANSACTION_ROLLBACK",
            event_id=event.id,
            order_id=order.id,
            error_code="INTEGRITY_ERROR",
        )
        raise
    except Exception:
        db.rollback()
        _log_payment_event(
            "PAYMENT_TRANSACTION_ROLLBACK",
            event_id=event.id,
            order_id=order.id,
            error_code="UNEXPECTED_ERROR",
        )
        raise

    duration_ms = round((time.monotonic() - started_at) * 1000, 2)
    _log_payment_event(
        "PAYMENT_PROCESSED",
        event_id=event.id,
        order_id=order.id,
        outcome="SUCCEEDED",
        duration_ms=duration_ms,
    )
    db.refresh(payment)
    return payment


def get_order_payment_status(db: Session, order_id: UUID, current_user: User) -> dict:
    order = db.scalar(select(Order).where(Order.id == order_id))
    if order is None:
        raise OrderNotFoundError()

    if current_user.role == UserRole.RIDER:
        raise PaymentAccessDeniedError()
    elif current_user.role == UserRole.CUSTOMER:
        if order.customer_id != current_user.id:
            raise PaymentAccessDeniedError()
    elif current_user.role == UserRole.RESTAURANT:
        restaurant_id = db.scalar(select(Restaurant.id).where(Restaurant.user_id == current_user.id))
        if restaurant_id is None or order.restaurant_id != restaurant_id:
            raise PaymentAccessDeniedError()
    elif current_user.role != UserRole.ADMIN:
        raise PaymentAccessDeniedError()

    payment = db.scalar(
        select(Payment)
        .where(Payment.order_id == order.id, Payment.status == PaymentStatus.SUCCEEDED)
        .order_by(Payment.created_at.desc())
    )
    return {
        "order_id": order.id,
        "payment_status": order.payment_status,
        "amount": order.total,
        "provider": payment.provider if payment else settings.payment_provider,
        "paid_at": payment.paid_at if payment and order.payment_status == PaymentStatus.SUCCEEDED else None,
    }
