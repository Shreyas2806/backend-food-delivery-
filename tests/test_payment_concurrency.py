import hashlib
import hmac
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.main import app
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.payment import Payment
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole


def _seed_payment_concurrency():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        cust = User(name="PC", email=f"pconc-c-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="PO", email=f"pconc-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([cust, owner])
        db.flush()
        rest = Restaurant(user_id=owner.id, name="PConc Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        db.add(rest)
        db.flush()
        item = MenuItem(restaurant_id=rest.id, name="Pasta", price=Decimal("400.00"), is_available=True)
        db.add(item)
        db.commit()
        return {
            "cust_token": create_access_token(cust.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "rest_id": rest.id,
            "item_id": item.id,
        }
    finally:
        db.close()


def _create_order(fx: dict) -> str:
    with TestClient(app) as client:
        resp = client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {fx['cust_token']}", "Idempotency-Key": f"pc-{uuid.uuid4().hex}"},
            json={
                "restaurant_id": str(fx["rest_id"]),
                "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
                "delivery_location": {"lat": 12.9716, "lng": 77.5946},
            },
        )
        assert resp.status_code == 201
        return resp.json()["id"]


def _build_signed_request(event_id: str, order_id: str, amount: float) -> tuple[bytes, dict]:
    payload = {"id": event_id, "type": "payment.succeeded", "data": {"order_id": order_id, "amount": amount}}
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(settings.payment_webhook_secret.encode("utf-8"), ts.encode("ascii") + b"." + raw_body, hashlib.sha256).hexdigest()
    return raw_body, {"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"}


def test_100_concurrent_identical_signed_webhooks():
    fx = _seed_payment_concurrency()
    order_id = _create_order(fx)
    raw_body, headers = _build_signed_request(f"evt_100_{uuid.uuid4().hex[:8]}", order_id, 400.0)

    workers = 100
    barrier = threading.Barrier(workers)

    def send(_):
        with TestClient(app) as local_client:
            barrier.wait(timeout=15)
            return local_client.post("/api/payments/webhook", content=raw_body, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        statuses = list(pool.map(send, range(workers)))

    assert all(s != 500 for s in statuses), f"Unexpected 500s: {statuses}"
    assert statuses.count(200) == 1
    assert statuses.count(409) == workers - 1

    db = SessionLocal()
    try:
        oid = uuid.UUID(order_id)
        assert db.query(Payment).filter_by(order_id=oid, status=PaymentStatus.SUCCEEDED).count() == 1
        assert db.get(Order, oid).payment_status == PaymentStatus.SUCCEEDED
    finally:
        db.close()


def test_concurrent_different_events_same_order_and_same_event_different_orders():
    fx = _seed_payment_concurrency()
    order_id = _create_order(fx)

    # 55. Different event IDs for same order
    workers = 10
    barrier1 = threading.Barrier(workers)

    def send_diff_evt(idx: int):
        raw_body, headers = _build_signed_request(f"evt_diff_{idx}_{uuid.uuid4().hex[:6]}", order_id, 400.0)
        with TestClient(app) as local_client:
            barrier1.wait(timeout=10)
            return local_client.post("/api/payments/webhook", content=raw_body, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        statuses1 = list(pool.map(send_diff_evt, range(workers)))

    assert statuses1.count(200) == 1
    assert statuses1.count(409) == workers - 1

    # 56. Same event ID for different orders
    o_a = _create_order(fx)
    o_b = _create_order(fx)
    shared_evt = f"evt_shared_{uuid.uuid4().hex[:8]}"
    barrier2 = threading.Barrier(2)

    def send_shared(oid: str):
        raw_body, headers = _build_signed_request(shared_evt, oid, 400.0)
        with TestClient(app) as local_client:
            barrier2.wait(timeout=10)
            return local_client.post("/api/payments/webhook", content=raw_body, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses2 = list(pool.map(send_shared, [o_a, o_b]))

    assert sorted(statuses2) == [200, 409]


def test_concurrent_payment_and_customer_cancellation():
    fx = _seed_payment_concurrency()
    order_id = _create_order(fx)
    raw_body, headers = _build_signed_request(f"evt_race_{uuid.uuid4().hex[:8]}", order_id, 400.0)
    barrier = threading.Barrier(2)

    def pay():
        with TestClient(app) as local_client:
            barrier.wait(timeout=10)
            return local_client.post("/api/payments/webhook", content=raw_body, headers=headers).status_code

    def cancel():
        with TestClient(app) as local_client:
            barrier.wait(timeout=10)
            return local_client.post(
                f"/api/orders/{order_id}/status",
                headers={"Authorization": f"Bearer {fx['cust_token']}"},
                json={"status": "CANCELLED", "reason": "Cancel race"},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pay = pool.submit(pay)
        f_can = pool.submit(cancel)
        s_pay = f_pay.result()
        s_can = f_can.result()

    assert s_can == 200
    assert s_pay in (200, 409)

    db = SessionLocal()
    try:
        oid = uuid.UUID(order_id)
        order = db.get(Order, oid)
        assert order.status == OrderStatus.CANCELLED
        payment = db.query(Payment).filter_by(order_id=oid).one()
        assert payment.needs_reconciliation is True
    finally:
        db.close()


def test_payment_transaction_rollback_and_retry(monkeypatch):
    fx = _seed_payment_concurrency()
    order_id = _create_order(fx)
    evt_id = f"evt_rb_{uuid.uuid4().hex[:8]}"
    raw_body, headers = _build_signed_request(evt_id, order_id, 400.0)

    original_commit = Session.commit

    def failing_commit(self):
        if any(isinstance(obj, Payment) for obj in self.new):
            raise RuntimeError("Simulated commit failure")
        return original_commit(self)

    monkeypatch.setattr(Session, "commit", failing_commit)
    with TestClient(app, raise_server_exceptions=False) as client:
        fail_resp = client.post("/api/payments/webhook", content=raw_body, headers=headers)
        assert fail_resp.status_code == 500
    monkeypatch.undo()

    db = SessionLocal()
    try:
        oid = uuid.UUID(order_id)
        assert db.query(Payment).filter_by(order_id=oid).count() == 0
        assert db.get(Order, oid).payment_status == PaymentStatus.PENDING
    finally:
        db.close()

    # Valid retry with same event_id succeeds after rollback
    with TestClient(app) as client:
        retry_resp = client.post("/api/payments/webhook", content=raw_body, headers=headers)
        assert retry_resp.status_code == 200
        assert retry_resp.json()["payment_status"] == "SUCCEEDED"
