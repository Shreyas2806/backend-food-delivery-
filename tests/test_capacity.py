from datetime import timedelta

import pytest

from app.core.redis import get_redis_client, rider_online_key
from app.database import SessionLocal
from app.models import DeliveryOffer, OfferStatus, Order, OrderStatus, PaymentStatus, Rider, User
from app.services.dispatch_locks import db_now
from app.workers.offer_expiration_worker import expire_pending_offers
from dispatch_support import assert_consistent, deliver, dispatch, expire, headers, respond, seed


def test_pending_capacity_delivery_retry_and_reuse(client):
    case = seed(3)
    a, b, c = case.orders
    first, second = dispatch(a), dispatch(b)
    assert dispatch(c) is None
    assert_consistent()
    assert respond(client, case.rider, first).status_code == 200
    assert dispatch(c) is None
    assert respond(client, case.rider, second).json()["active_orders"] == 2
    assert dispatch(c) is None
    assert dispatch(a) is None
    assert_consistent()
    for status in ("PICKED_UP", "DELIVERED", "DELIVERED"):
        assert deliver(client, case.rider, a, status).status_code == 200
    with SessionLocal() as db:
        assert db.get(Rider, case.rider.id).active_orders == 1
        assert db.get(Order, a.id).rider_id == case.rider.id
    assert dispatch(c).rider_id == case.rider.id
    assert_consistent()


def test_reserved_rider_does_not_block_radius_expansion():
    case = seed(3, capacity=1, distances=(.001, .055, .176))
    assert [dispatch(order).rider_id for order in case.orders] == [r.id for r in case.riders]
    assert_consistent()


def test_equal_distance_is_deterministic():
    case = seed(distances=(.01, .01))
    assert dispatch(case.order).rider_id == min(r.id for r in case.riders)


@pytest.mark.parametrize("mode", ["inactive", "outside", "cancelled", "unpaid", "accepted", "offline"])
def test_ineligible(mode):
    case = seed(distances=(.25 if mode == "outside" else .001,))
    with SessionLocal() as db:
        if mode == "inactive":
            db.get(User, case.rider.user_id).is_active = False
        if mode == "offline":
            get_redis_client().delete(rider_online_key(case.rider.id))
        if mode in ("cancelled", "accepted"):
            db.get(Order, case.order.id).status = OrderStatus(mode.upper())
        if mode == "unpaid":
            db.get(Order, case.order.id).payment_status = PaymentStatus.PENDING
        db.commit()
    assert dispatch(case.order) is None


@pytest.mark.parametrize("mode,code", [
    ("offline", "RIDER_OFFLINE"), ("full", "RIDER_CAPACITY_EXCEEDED"), ("cancelled", "OFFER_NOT_PENDING"),
    ("rejected", "OFFER_ALREADY_REJECTED"), ("expired", "OFFER_EXPIRED"), ("unavailable", "RIDER_UNAVAILABLE"),
])
def test_failed_acceptance(client, mode, code):
    case = seed()
    offer = dispatch(case.order)
    with SessionLocal() as db:
        if mode == "offline":
            get_redis_client().delete(rider_online_key(case.rider.id))
        if mode == "full":
            db.get(Rider, case.rider.id).active_orders = 2
        if mode == "cancelled":
            db.get(DeliveryOffer, offer.id).status = OfferStatus.CANCELLED
        if mode == "unavailable":
            db.get(Rider, case.rider.id).is_available = False
        if mode == "rejected":
            assert respond(client, case.rider, offer, "reject").is_success
        if mode == "expired":
            expire(offer)
        db.commit()
    response = respond(client, case.rider, offer)
    assert response.status_code == 409 and response.json()["error"]["code"] == code
    if mode in ("expired", "cancelled", "rejected"):
        assert client.get(f"/api/riders/{case.rider.id}/offers", headers=headers(case.rider)).json() == {"offers": []}
    with SessionLocal() as db:
        assert db.get(Order, case.order.id).rider_id is None


def test_release_on_reject_expiration_and_cooldown(client):
    case = seed(3, capacity=1)
    first = dispatch(case.order)
    assert respond(client, case.rider, first, "reject").is_success
    assert dispatch(case.order) is None
    second = dispatch(case.orders[1])
    expire(second)
    with SessionLocal() as db:
        assert expire_pending_offers(db) == 1
        db.get(DeliveryOffer, first.id).updated_at = db_now(db) - timedelta(minutes=5)
        db.commit()
    assert dispatch(case.order).attempt_number == 2
    assert_consistent()
