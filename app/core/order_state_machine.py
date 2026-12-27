from datetime import datetime
from uuid import UUID

from app.core.exceptions import (
    CancellationNotAllowedError,
    InvalidStatusTransitionError,
    OrderAccessDeniedError,
    PaymentRequiredError,
    RiderNotAssignedError,
)
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.user import User, UserRole

ALLOWED_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PLACED: {OrderStatus.ACCEPTED, OrderStatus.CANCELLED},
    OrderStatus.ACCEPTED: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {OrderStatus.PICKED_UP},
    OrderStatus.PICKED_UP: {OrderStatus.DELIVERED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}

STATUS_TIMESTAMP_FIELDS: dict[OrderStatus, str] = {
    OrderStatus.ACCEPTED: "accepted_at",
    OrderStatus.READY: "ready_at",
    OrderStatus.PICKED_UP: "picked_up_at",
    OrderStatus.DELIVERED: "delivered_at",
    OrderStatus.CANCELLED: "cancelled_at",
}


def validate_order_ownership(
    user: User,
    order: Order,
    *,
    restaurant_id: UUID | None = None,
    rider_id: UUID | None = None,
) -> None:
    if user.role == UserRole.ADMIN:
        return
    if user.role == UserRole.CUSTOMER and order.customer_id == user.id:
        return
    if user.role == UserRole.RESTAURANT and restaurant_id is not None and order.restaurant_id == restaurant_id:
        return
    if user.role == UserRole.RIDER and rider_id is not None and order.rider_id == rider_id:
        return
    raise OrderAccessDeniedError()


def validate_transition(current_status: OrderStatus, target_status: OrderStatus) -> None:
    if current_status == target_status:
        return
    allowed = ALLOWED_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise InvalidStatusTransitionError(current_status.value, target_status.value)


def validate_payment_requirement(order: Order, target_status: OrderStatus) -> None:
    if target_status == OrderStatus.ACCEPTED and order.payment_status != PaymentStatus.SUCCEEDED:
        raise PaymentRequiredError()


def validate_transition_permission(
    user: User,
    order: Order,
    target_status: OrderStatus,
    *,
    restaurant_id: UUID | None = None,
    rider_id: UUID | None = None,
    reason: str | None = None,
) -> None:
    if target_status == OrderStatus.PLACED:
        raise OrderAccessDeniedError("Orders cannot be transitioned to PLACED")

    if target_status in {OrderStatus.ACCEPTED, OrderStatus.READY}:
        if user.role != UserRole.RESTAURANT or restaurant_id is None or order.restaurant_id != restaurant_id:
            raise OrderAccessDeniedError("Only the owning restaurant can perform this transition")
        return

    if target_status in {OrderStatus.PICKED_UP, OrderStatus.DELIVERED}:
        if user.role != UserRole.RIDER or rider_id is None or order.rider_id != rider_id:
            raise RiderNotAssignedError()
        return

    if target_status == OrderStatus.CANCELLED:
        if user.role == UserRole.RIDER:
            raise CancellationNotAllowedError("Riders cannot cancel orders", status_code=403)
        if user.role == UserRole.CUSTOMER:
            if order.customer_id != user.id:
                raise OrderAccessDeniedError()
            if order.status != OrderStatus.PLACED and order.status != OrderStatus.CANCELLED:
                raise CancellationNotAllowedError("Customers can only cancel PLACED orders", status_code=409)
            return
        if user.role == UserRole.RESTAURANT:
            if restaurant_id is None or order.restaurant_id != restaurant_id:
                raise OrderAccessDeniedError()
            if not reason or not reason.strip():
                raise CancellationNotAllowedError(
                    "Cancellation reason is required for restaurant cancellations", status_code=400
                )
            return
        if user.role == UserRole.ADMIN:
            if not reason or not reason.strip():
                raise CancellationNotAllowedError(
                    "Cancellation reason is required for admin cancellations", status_code=400
                )
            return

    raise OrderAccessDeniedError()


def apply_status_timestamp(order: Order, target_status: OrderStatus, timestamp: datetime) -> None:
    field_name = STATUS_TIMESTAMP_FIELDS.get(target_status)
    if field_name:
        setattr(order, field_name, timestamp)
