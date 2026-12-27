from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.database import SessionLocal
from app.models import Order, OrderStatusHistory
from dispatch_support import seed, race, deliver, dispatch, respond, assert_consistent
from test_final_features import independent_api
from test_order_concurrency import _seed_concurrency_fixtures
from tracking_support import auth


def test_dropped_reply_cross_instance(client):
    actors = _seed_concurrency_fixtures()
    payload = dict(restaurant_id=str(actors["restaurant_id"]),
                   items=[dict(menu_item_id=str(actors["item_id"]), quantity=1)],
                   delivery_location=dict(lat=13, lng=77))
    key = uuid4().hex
    headers = {"Idempotency-Key": key, "Authorization": "Bearer " + actors["customer_token"]}
    with independent_api() as other:
        # Discard the committed response, then replay through another application process.
        with other.stream("POST", "/api/orders", json=payload, headers=headers) as first:
            assert first.status_code == 201
        results = race(*(lambda c=c: c.post("/api/orders", headers=headers, json=payload)
                         for c in (client, other)))
        assert [r.status_code for r in results] == [200, 200]
        assert len({r.json()["id"] for r in results}) == 1
    with SessionLocal() as db:
        row = db.scalars(select(Order).where(Order.idempotency_key == key)).one()
        assert db.query(OrderStatusHistory).filter_by(order_id=row.id).count() == 1


def test_cancellation_during_group_acceptance_and_duplicate_completion(client, monkeypatch):
    monkeypatch.setattr(settings, "enable_order_batching", True)
    case = seed(count=2)
    a, b = case.orders
    first, second = dispatch(a), dispatch(b)
    def cancel(order):
        return client.post(f"/api/orders/{order.id}/status", json={"status": "CANCELLED"}, headers=auth(order))
    answers = race(lambda: cancel(a), lambda: cancel(b), lambda: respond(client, case.rider, first),
                   lambda: respond(client, case.rider, second))
    assert [r.status_code for r in answers] == [409, 409, 200, 200]
    assert deliver(client, case.rider, a, "PICKED_UP").is_success
    results = race(*[lambda: deliver(client, case.rider, a, "DELIVERED") for _ in range(6)])
    assert all(r.is_success for r in results)
    assert_consistent()
    with SessionLocal() as db:
        assert db.query(OrderStatusHistory).filter_by(order_id=a.id, new_status="DELIVERED").count() == 1


def test_replay_while_dispatching(client):
    from test_payments import _create_test_order, _sign_and_send
    from app.models import Payment, OrderStatus
    from uuid import UUID
    oid, _ = _create_test_order(client)
    payload = dict(id=uuid4().hex, type="payment.succeeded", data=dict(order_id=oid, amount=500))
    assert _sign_and_send(client, payload).is_success
    with SessionLocal() as db:
        order = db.get(Order, UUID(oid))
        order.status = OrderStatus.READY
        db.commit()
    replay, _ = race(lambda: _sign_and_send(client, payload), lambda: dispatch(order))
    assert replay.status_code == 409
    with SessionLocal() as db:
        assert db.query(Payment).filter_by(order_id=order.id).count() == 1
