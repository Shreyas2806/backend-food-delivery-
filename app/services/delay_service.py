"""Classify observable conditions independently of any language model."""
from datetime import datetime

from app.core.config import settings
from app.models import OrderStatus as Stage, PaymentStatus
from app.schemas.delay import Delay, Reason, Severity
from app.schemas.support import DispatchResult, LocationResult, PaymentResult, StatusResult


def minutes(start, end):
    if start is None or end is None or start > end:
        return None
    return (end - start).total_seconds() / 60


def severity(over):
    if over is None:
        return Severity.UNKNOWN
    if over <= 0:
        return Severity.NONE
    if over >= settings.delay_high_threshold_minutes:
        return Severity.HIGH
    if over >= settings.delay_medium_threshold_minutes:
        return Severity.MEDIUM
    return Severity.LOW


def classify_delay(order: StatusResult, payment: PaymentResult, location: LocationResult,
                   dispatch: DispatchResult, now: datetime) -> Delay:
    stage = order.status
    if stage in (Stage.DELIVERED, Stage.CANCELLED):
        return Delay(delay_reason=Reason.NOT_APPLICABLE, delay_detected=False, severity=Severity.NONE,
                     delay_minutes=0, evidence=[f"Order is {stage.value}"])
    if stage == Stage.PLACED and payment.payment_status == PaymentStatus.PENDING:
        return Delay(delay_reason=Reason.PAYMENT_PENDING, delay_detected=False, severity=Severity.NONE,
                     stage_elapsed_minutes=minutes(order.created_at, now), delay_minutes=0,
                     evidence=["Payment confirmation is pending. The acceptance timer has not started."])

    evidence = []
    if stage == Stage.PLACED:
        start = payment.paid_at if payment.payment_status == PaymentStatus.SUCCEEDED else None
        sla = settings.restaurant_acceptance_sla_minutes
        reason = Reason.RESTAURANT_ACCEPTANCE_DELAY
    elif stage == Stage.ACCEPTED:
        start, sla = order.accepted_at, settings.restaurant_preparation_sla_minutes
        reason = Reason.RESTAURANT_PREPARATION_DELAY
    elif stage == Stage.READY and not order.rider_assigned:
        start, sla = order.ready_at, settings.rider_assignment_sla_minutes
        reason = Reason.UNKNOWN
        evidence.append("No rider assigned")
    elif stage == Stage.READY:
        start, sla = order.assigned_at, settings.rider_pickup_sla_minutes
        reason = Reason.RIDER_PICKUP_DELAY
    else:
        start, sla = order.picked_up_at, settings.delivery_sla_minutes
        reason = Reason.DELIVERY_DELAY

    elapsed = minutes(start, now)
    over = None if elapsed is None else max(0.0, elapsed - sla)
    if elapsed is None:
        evidence.append("Stage start time could not be verified")
        reason = Reason.UNKNOWN
    else:
        evidence.append(f"{stage.value} stage elapsed {elapsed:.2f} minutes, threshold {sla} minutes")
        if not over:
            reason = Reason.NO_DELAY

    if stage == Stage.READY and not order.rider_assigned and over:
        observations = []
        if dispatch.dispatch_backlog:
            observations.append((Reason.DISPATCH_DELAY, "Dispatch work is overdue or failed repeatedly"))
        if dispatch.expired_offers:
            observations.append((Reason.OFFER_TIMEOUT, f"Expired offers recorded: {dispatch.expired_offers}"))
        if dispatch.rejected_offers:
            observations.append((Reason.RIDER_REJECTION, f"Declined offers recorded: {dispatch.rejected_offers}"))
        if dispatch.eligible_riders_available is False and not dispatch.pending_offers:
            observations.append((Reason.RIDER_UNAVAILABLE, "No eligible riders found in the current search area"))
        if observations:
            reason = observations[0][0]
            evidence.extend(item[1] for item in observations)
        else:
            evidence.append("Cause not established")

    if stage in (Stage.READY, Stage.PICKED_UP) and order.rider_assigned and location.is_online is False:
        reason = Reason.RIDER_OFFLINE
        evidence.append("Rider presence expired. This does not establish the cause of a delay.")

    return Delay(delay_reason=reason, delay_detected=None if over is None else over > 0,
                 severity=severity(over), stage_elapsed_minutes=elapsed, delay_minutes=over, evidence=evidence)
