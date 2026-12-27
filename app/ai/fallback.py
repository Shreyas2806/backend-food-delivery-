"""Both execution paths use this renderer. Only server-owned text can reach the answer."""
from app.models import OrderStatus as Stage, PaymentStatus
from app.schemas.delay import Reason
from app.schemas.support import Intent as I

PAYMENT = {
    PaymentStatus.PENDING: "Payment confirmation is pending.",
    PaymentStatus.FAILED: "The payment failed.",
    PaymentStatus.SUCCEEDED: "Your payment was successful.",
    PaymentStatus.REFUNDED: "Your payment is recorded as refunded.",
}
REASONS = {
    Reason.NO_DELAY: "The current stage is within its expected time.",
    Reason.PAYMENT_PENDING: "We are waiting for payment confirmation.",
    Reason.RESTAURANT_ACCEPTANCE_DELAY: "Restaurant acceptance is taking longer than expected.",
    Reason.RESTAURANT_PREPARATION_DELAY: "Preparation is taking longer than expected.",
    Reason.RIDER_UNAVAILABLE: "Assignment is overdue and no eligible rider was found nearby.",
    Reason.OFFER_TIMEOUT: "Assignment is overdue and at least one delivery offer expired.",
    Reason.RIDER_REJECTION: "Assignment is overdue and at least one delivery offer was declined.",
    Reason.DISPATCH_DELAY: "Assignment is overdue and dispatch processing has been delayed.",
    Reason.RIDER_PICKUP_DELAY: "Pickup is taking longer than expected.",
    Reason.RIDER_OFFLINE: "The rider appears offline and a live estimate is unavailable.",
    Reason.DELIVERY_DELAY: "Delivery is taking longer than expected, but the cause is unconfirmed.",
    Reason.NOT_APPLICABLE: "",
}


def status_text(order):
    if order.status == Stage.PLACED:
        if order.payment_status == PaymentStatus.SUCCEEDED:
            return "Your order has been placed and is awaiting restaurant acceptance."
        return "Your order has been placed."
    if order.status == Stage.READY:
        if order.rider_assigned:
            return "Your food is ready and a rider has been assigned for pickup."
        return "Your food is ready and is waiting for a rider to be assigned."
    return {
        Stage.ACCEPTED: "The restaurant has accepted your order and is preparing your food.",
        Stage.PICKED_UP: "Your order has been picked up and is on its way.",
        Stage.DELIVERED: "Your order has been delivered.",
        Stage.CANCELLED: "Your order has been cancelled.",
    }[order.status]


def render(intent, tools, plan=None):
    order = tools["get_order_status"]
    if intent == I.UNSUPPORTED:
        return "I can only answer questions about the status, payment, tracking or history of this order."
    status = status_text(order)
    detail = estimate = ""
    terminal = order.status in (Stage.DELIVERED, Stage.CANCELLED)
    if intent == I.PAYMENT_STATUS:
        detail = PAYMENT[tools["get_payment_status"].payment_status]
    elif intent == I.ORDER_HISTORY:
        events = tools["get_order_history"].history
        detail = ("Recorded stages were " + " → ".join(h.status.value.lower().replace("_", " ") for h in events)
                  + ".") if events else "The detailed timeline is unavailable."
    elif intent == I.ORDER_CANCELLATION_STATUS:
        detail = ("I cannot confirm the cancellation reason." if order.status == Stage.CANCELLED
                  else "There is no cancellation recorded for this order.")
    elif intent == I.DELAY_REASON:
        delay = tools["get_delay_reason"]
        detail = REASONS.get(delay.delay_reason) or ""
        if delay.delay_reason == Reason.UNKNOWN:
            detail = ("This is taking longer than expected, but I cannot confirm why." if delay.delay_detected
                      else "I cannot verify the timing of this stage.")
        if delay.delay_reason == Reason.RIDER_OFFLINE and delay.delay_detected:
            detail = "This stage is overdue and the rider appears offline, but the cause is unconfirmed."
    elif intent == I.RIDER_STATUS and not terminal:
        location = tools["get_rider_location"]
        if not location.rider_assigned:
            detail = "No rider is assigned yet."
        elif location.is_online is True:
            detail = "Your assigned rider is online."
        elif location.is_online is False:
            detail = "Your assigned rider appears offline."
        else:
            detail = "I cannot confirm your assigned rider’s current location."
    elif order.status == Stage.PLACED and order.payment_status != PaymentStatus.SUCCEEDED:
        detail = PAYMENT[order.payment_status]
    elif intent == I.RESTAURANT_STATUS and order.status in (Stage.PICKED_UP, Stage.DELIVERED):
        if order.accepted_at:
            detail = "The restaurant accepted the order."

    eta = tools.get("get_delivery_eta")
    if eta and not terminal:
        if eta.eta_minutes is not None:
            distance = f" with about {eta.distance_km:g} km remaining" if plan and plan.include_distance else ""
            estimate = f"Estimated delivery is in about {eta.eta_minutes} minutes{distance}."
        elif intent == I.DELIVERY_ETA:
            estimate = "I cannot currently confirm the estimated delivery time."
    if plan and plan.style == "ANSWER_FIRST":
        parts = [detail, estimate, status]
    else:
        parts = [status, detail, estimate]
    return " ".join(part for part in parts if part)
