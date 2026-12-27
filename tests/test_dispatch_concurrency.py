import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from sqlalchemy import event

from app.core.redis import get_redis_client, rider_online_key
from app.database import SessionLocal, engine
from app.models import DeliveryOffer, DispatchOutbox, Rider
from app.services.dispatch_locks import db_now, lock_order
from app.services.outbox_service import claim_due_outbox_events, enqueue_dispatch_outbox_event
from app.workers.offer_expiration_worker import expire_pending_offers
from dispatch_support import assert_consistent, deliver, dispatch, expire, race, respond, seed


def cleanup():
    with SessionLocal() as db:
        return expire_pending_offers(db)


def test_100_http_accepts_one_assignment(client):
    case = seed()
    offer = dispatch(case.order)
    results = race(*([lambda: respond(client, case.rider, offer)] * 100))
    assert all(r.status_code == 200 and r.json()["active_orders"] == 1 for r in results), Counter(r.status_code for r in results)
    assert_consistent()


def test_workers_same_order_and_same_rider():
    case = seed(10, capacity=2)
    offers = race(*([lambda: dispatch(case.order)] * 8))
    assert sum(x is not None for x in offers) == 1
    other = race(*(lambda order=o: dispatch(order) for o in case.orders[1:]))
    assert sum(x is not None for x in other) == 1
    assert_consistent()


def test_final_slot_competing_accepts(client):
    case = seed(2)
    offers = [dispatch(o) for o in case.orders]
    # Simulate a late reduction in configured capacity.
    with SessionLocal() as db:
        db.get(Rider, case.rider.id).capacity = 1
        db.commit()
    results = race(*(lambda offer=o: respond(client, case.rider, offer) for o in offers))
    assert sorted(r.status_code for r in results) == [200, 409]
    loser = offers[next(i for i, r in enumerate(results) if r.status_code == 409)]
    assert respond(client, case.rider, loser, "reject").is_success
    assert_consistent()


def test_reject_vs_accept(client):
    case = seed()
    offer = dispatch(case.order)
    results = race(lambda: respond(client, case.rider, offer), lambda: respond(client, case.rider, offer, "reject"))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert_consistent()


def test_expire_vs_accept_and_reserve(client):
    case = seed(2, capacity=1)
    offer = dispatch(case.order)
    expire(offer)
    a, b, c, reply, fresh = race(cleanup, cleanup, cleanup, lambda: respond(client, case.rider, offer),
                                 lambda: dispatch(case.orders[1]))
    assert a + b + c == 1 and reply.status_code == 409 and fresh
    with SessionLocal() as db:
        assert db.query(DispatchOutbox).filter_by(event_type="ORDER_REDISPATCH").count() == 1
    assert_consistent()


@pytest.mark.parametrize("mode", ["expired", "offline"])
def test_revalidate_after_lock_wait(client, mode):
    case = seed()
    offer = dispatch(case.order)
    reached_lock = Event()

    def before(conn, cursor, sql, params, context, many):
        if "FROM orders" in sql and "FOR UPDATE" in sql:
            reached_lock.set()

    with ThreadPoolExecutor(1) as pool, SessionLocal() as db:
        lock_order(db, case.order.id)
        event.listen(engine, "before_cursor_execute", before)
        try:
            request = pool.submit(respond, client, case.rider, offer)
            assert reached_lock.wait(5)
            if mode == "expired":
                row = db.get(DeliveryOffer, offer.id)
                row.expires_at = db_now(db) + timedelta(milliseconds=150)
                row.offered_at = row.expires_at - timedelta(seconds=30)
                db.flush()
                time.sleep(.2)
            else:
                get_redis_client().pexpire(rider_online_key(case.rider.id), 30)
                time.sleep(.08)
            db.commit()
            result = request.result(timeout=10)
        finally:
            event.remove(engine, "before_cursor_execute", before)
    assert result.status_code == 409
    assert result.json()["error"]["code"] == ("OFFER_EXPIRED" if mode == "expired" else "RIDER_OFFLINE")
    assert_consistent()


def test_delivery_vs_assignment(client):
    case = seed(2)
    first, second = [dispatch(o) for o in case.orders]
    assert respond(client, case.rider, first).is_success
    assert deliver(client, case.rider, case.order, "PICKED_UP").is_success
    results = race(lambda: deliver(client, case.rider, case.order, "DELIVERED"),
                   lambda: respond(client, case.rider, second),
                   lambda: deliver(client, case.rider, case.order, "DELIVERED"))
    assert all(r.is_success for r in results)
    with SessionLocal() as db:
        assert db.get(Rider, case.rider.id).active_orders == 1
    assert_consistent()


def test_multiple_outbox_claims():
    case = seed(24)
    with SessionLocal() as db:
        for order in case.orders:
            enqueue_dispatch_outbox_event(db, order_id=order.id)
        db.commit()

    def claim():
        with SessionLocal() as db:
            return [row.id for row in claim_due_outbox_events(db, 6)]

    ids = sum(race(*([claim] * 6)), [])
    assert len(ids) == len(set(ids)) == 24
