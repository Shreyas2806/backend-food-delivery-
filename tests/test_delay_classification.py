from datetime import datetime, timedelta, timezone

import pytest

from app.schemas.support import DispatchResult, LocationResult, PaymentResult, StatusResult
from app.services.delay_service import classify_delay, severity

NOW = datetime.now(timezone.utc)


def assess(stage, age, assigned=False, online=None, paid="SUCCEEDED", **offers):
    then = NOW - timedelta(minutes=age) if age is not None else None
    status = StatusResult(status=stage, payment_status=paid, rider_assigned=assigned, created_at=then or NOW,
                          accepted_at=then if stage == "ACCEPTED" else None, ready_at=then if stage == "READY" else None,
                          assigned_at=then if assigned else None, picked_up_at=then if stage == "PICKED_UP" else None,
                          delivered_at=None, cancelled_at=None)
    return classify_delay(status, PaymentResult(payment_status=paid, amount=10, paid_at=then if paid == "SUCCEEDED" else None),
                          LocationResult(rider_assigned=assigned, is_online=online),
                          DispatchResult(rider_assigned=assigned, dispatch_state="WAITING", **offers), NOW)


@pytest.mark.parametrize("stage, age, flags, reason", [
    ("PLACED", 100, {"paid": "PENDING"}, "PAYMENT_PENDING"),
    ("PLACED", 6, {}, "RESTAURANT_ACCEPTANCE_DELAY"),
    ("ACCEPTED", 26, {}, "RESTAURANT_PREPARATION_DELAY"),
    ("READY", 6, {"eligible_riders_available": False}, "RIDER_UNAVAILABLE"),
    ("READY", 6, {"expired_offers": 1}, "OFFER_TIMEOUT"),
    ("READY", 6, {"rejected_offers": 1}, "RIDER_REJECTION"),
    ("READY", 11, {"assigned": True}, "RIDER_PICKUP_DELAY"),
    ("READY", 3, {"assigned": True, "online": False}, "RIDER_OFFLINE"),
    ("PICKED_UP", 31, {"assigned": True}, "DELIVERY_DELAY"),
    ("READY", 6, {"dispatch_backlog": True}, "DISPATCH_DELAY"),
    ("READY", 6, {}, "UNKNOWN"),
    ("READY", 6, {"eligible_riders_available": False, "pending_offers": 1}, "UNKNOWN"),
    ("PLACED", 5, {}, "NO_DELAY"), ("ACCEPTED", 25, {}, "NO_DELAY"),
    ("READY", 5, {}, "NO_DELAY"), ("READY", 10, {"assigned": True}, "NO_DELAY"),
    ("PICKED_UP", 30, {}, "NO_DELAY"), ("DELIVERED", 60, {}, "NOT_APPLICABLE"),
    ("CANCELLED", 60, {}, "NOT_APPLICABLE"),
])
def test_reason(stage, age, flags, reason):
    assert assess(stage, age, **flags).delay_reason == reason


@pytest.mark.parametrize("over, expected", [(None, "UNKNOWN"), (0, "NONE"), (.01, "LOW"),
                                             (9.99, "LOW"), (10, "MEDIUM"), (19.99, "MEDIUM"), (20, "HIGH")])
def test_severity(over, expected):
    assert severity(over) == expected


def test_priority_and_timing():
    result = assess("READY", 17, expired_offers=2, rejected_offers=3, eligible_riders_available=False)
    assert result.delay_reason == "OFFER_TIMEOUT" and len(result.evidence) == 5
    assert result.stage_elapsed_minutes == 17 and result.delay_minutes == 12 and result.severity == "MEDIUM"
    assert assess("READY", 30, expired_offers=2, dispatch_backlog=True).delay_reason == "DISPATCH_DELAY"
    assert assess("PICKED_UP", 40, assigned=True, online=False).delay_reason == "RIDER_OFFLINE"
    for age in (None, -5):
        missing = assess("ACCEPTED", age)
        assert missing.delay_detected is None and missing.severity == "UNKNOWN" and missing.delay_minutes is None
