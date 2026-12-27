from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.models import OrderStatus
from app.schemas.tracking import LocationSample
from app.services.eta_service import (
    calculate_eta_minutes, calculate_haversine_distance, calculate_smoothed_speed,
    calculate_tracking_eta, movement_speed,
)


def test_distance_and_speed():
    assert calculate_haversine_distance(0, 0, 0, 0) == 0
    assert calculate_haversine_distance(0, 0, 0, 1) == pytest.approx(111.195, abs=.01)
    for invalid in (None, 91, float("nan"), float("inf")):
        assert calculate_haversine_distance(invalid, 0, 0, 0) is None
    assert calculate_smoothed_speed(20, 10) == 17
    for speed in (0, -1, None, float("inf"), float("nan")):
        assert calculate_eta_minutes(6.5, speed, pickup=True) == 22
    assert calculate_eta_minutes(-5) is None


def test_lifecycle_and_movement():
    order = SimpleNamespace(id=uuid4(), status=OrderStatus.READY, rider_id=uuid4(),
                            pickup=(0, .01), destination=(0, .05))
    now = datetime.now(timezone.utc)

    def sample(lng, seconds=0):
        return LocationSample(event="rider.location.updated", rider_id=order.rider_id, lat=0,
                              lng=lng, timestamp=now - timedelta(seconds=seconds))

    ready = calculate_tracking_eta(order, sample(.03), now=now)
    assert ready.distance_km == pytest.approx(.06 * 111.195 * 1.3, abs=.001)
    assert ready.estimated_arrival_at.tzinfo == timezone.utc
    order.status = OrderStatus.PICKED_UP
    closer = calculate_tracking_eta(order, sample(.04), now=now)
    farther = calculate_tracking_eta(order, sample(.02), now=now)
    assert 0 <= closer.eta_minutes < farther.eta_minutes < ready.eta_minutes
    assert movement_speed(sample(0, 5), sample(1), 17) == 17
    assert movement_speed(sample(0, 5), sample(.000125), 20) == pytest.approx(17, abs=.02)
    assert movement_speed(sample(0), sample(.001), 18) == 18
    assert movement_speed(sample(0, 61), sample(.001), 18) == 20
    assert calculate_tracking_eta(order, sample(.02, 60), now=now).location is None
    assert calculate_tracking_eta(order, None).eta_minutes is None
    order.rider_id = None
    assert calculate_tracking_eta(order).eta_minutes is None
    for status in (OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.CANCELLED, OrderStatus.DELIVERED):
        order.status = status
        assert calculate_tracking_eta(order).eta_minutes == (0 if status == OrderStatus.DELIVERED else None)
