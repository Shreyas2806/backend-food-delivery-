import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.main import app
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.order_status_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole


def _seed_concurrency_fixtures():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        customer = User(name="CC", email=f"conc-c-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="CO", email=f"conc-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([customer, owner])
        db.flush()
        rest = Restaurant(user_id=owner.id, name="Conc Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        db.add(rest)
        db.flush()
        item = MenuItem(restaurant_id=rest.id, name="Pizza", price=Decimal("300.00"), is_available=True)
        db.add(item)
        db.commit()
        return {
            "customer_id": customer.id,
            "customer_token": create_access_token(customer.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "restaurant_id": rest.id,
            "item_id": item.id,
        }
    finally:
        db.close()


def test_100_concurrent_identical_order_requests():
    fx = _seed_concurrency_fixtures()
    key = f"conc-100-{uuid.uuid4().hex}"
    payload = {
        "restaurant_id": str(fx["restaurant_id"]),
        "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 2}],
        "delivery_location": {"lat": 12.9716, "lng": 77.5946},
    }
    headers = {"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": key}
    workers = 100
    barrier = threading.Barrier(workers)

    def send_request():
        with TestClient(app) as local_client:
            barrier.wait(timeout=15)
            resp = local_client.post("/api/orders", headers=headers, json=payload)
            return resp.status_code, resp.json()

    with ThreadPoolExecutor(max_workers=25) as pool:
        # Use 25-thread batches? Wait: barrier(100) needs 100 threads! Let's use max_workers=100.
        pass

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _: send_request(), range(workers)))

    statuses = [status for status, _ in results]
    assert all(s in (200, 201) for s in statuses), f"Unexpected statuses: {set(statuses)}"
    order_ids = {body["id"] for _, body in results}
    assert len(order_ids) == 1
    order_id = uuid.UUID(next(iter(order_ids)))

    db = SessionLocal()
    try:
        assert db.query(Order).filter_by(customer_id=fx["customer_id"], idempotency_key=key).count() == 1
        assert db.query(OrderItem).filter_by(order_id=order_id).count() == 1
        assert db.query(OrderStatusHistory).filter_by(order_id=order_id).count() == 1
    finally:
        db.close()


def test_concurrent_restaurant_acceptance_and_ready():
    fx = _seed_concurrency_fixtures()
    with TestClient(app) as client:
        order_resp = client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": f"acc-{uuid.uuid4().hex}"},
            json={
                "restaurant_id": str(fx["restaurant_id"]),
                "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
                "delivery_location": {"lat": 12.9716, "lng": 77.5946},
            },
        )
        order_id = order_resp.json()["id"]

    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        order.payment_status = PaymentStatus.SUCCEEDED
        db.commit()
    finally:
        db.close()

    workers = 10
    barrier = threading.Barrier(workers)

    def send_status(target: str):
        with TestClient(app) as local_client:
            barrier.wait(timeout=10)
            resp = local_client.post(
                f"/api/orders/{order_id}/status",
                headers={"Authorization": f"Bearer {fx['owner_token']}"},
                json={"status": target},
            )
            return resp.status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        acc_statuses = list(pool.map(lambda _: send_status("ACCEPTED"), range(workers)))
    assert all(s == 200 for s in acc_statuses)

    barrier_ready = threading.Barrier(workers)

    def send_ready(_):
        with TestClient(app) as local_client:
            barrier_ready.wait(timeout=10)
            resp = local_client.post(
                f"/api/orders/{order_id}/status",
                headers={"Authorization": f"Bearer {fx['owner_token']}"},
                json={"status": "READY"},
            )
            return resp.status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        ready_statuses = list(pool.map(send_ready, range(workers)))
    assert all(s == 200 for s in ready_statuses)

    db = SessionLocal()
    try:
        oid = uuid.UUID(order_id)
        acc_count = db.query(OrderStatusHistory).filter_by(order_id=oid, new_status=OrderStatus.ACCEPTED).count()
        ready_count = db.query(OrderStatusHistory).filter_by(order_id=oid, new_status=OrderStatus.READY).count()
        assert acc_count == 1
        assert ready_count == 1
    finally:
        db.close()


def test_concurrent_acceptance_and_customer_cancellation():
    fx = _seed_concurrency_fixtures()
    with TestClient(app) as client:
        order_resp = client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": f"race-{uuid.uuid4().hex}"},
            json={
                "restaurant_id": str(fx["restaurant_id"]),
                "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
                "delivery_location": {"lat": 12.9716, "lng": 77.5946},
            },
        )
        order_id = order_resp.json()["id"]

    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        order.payment_status = PaymentStatus.SUCCEEDED
        db.commit()
    finally:
        db.close()

    barrier = threading.Barrier(2)

    def restaurant_accept():
        with TestClient(app) as local_client:
            barrier.wait(timeout=10)
            return local_client.post(
                f"/api/orders/{order_id}/status",
                headers={"Authorization": f"Bearer {fx['owner_token']}"},
                json={"status": "ACCEPTED"},
            ).status_code

    def customer_cancel():
        with TestClient(app) as local_client:
            barrier.wait(timeout=10)
            return local_client.post(
                f"/api/orders/{order_id}/status",
                headers={"Authorization": f"Bearer {fx['customer_token']}"},
                json={"status": "CANCELLED", "reason": "Cancel race"},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_acc = pool.submit(restaurant_accept)
        f_can = pool.submit(customer_cancel)
        s_acc = f_acc.result()
        s_can = f_can.result()

    assert {s_acc, s_can} == {200, 409}

    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        history = db.query(OrderStatusHistory).filter_by(order_id=order.id).all()
        assert order.status in (OrderStatus.ACCEPTED, OrderStatus.CANCELLED)
        assert len(history) == 2
    finally:
        db.close()


def test_transaction_rollback_on_item_and_history_failures(monkeypatch):
    fx = _seed_concurrency_fixtures()
    key = f"rb-{uuid.uuid4().hex}"

    # 65. Rollback during item insertion failure
    original_add_all = Session.add_all

    def failing_add_all(self, instances):
        if any(isinstance(obj, OrderItem) for obj in instances):
            raise RuntimeError("Simulated item insertion failure")
        return original_add_all(self, instances)

    monkeypatch.setattr(Session, "add_all", failing_add_all)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": key},
            json={
                "restaurant_id": str(fx["restaurant_id"]),
                "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
                "delivery_location": {"lat": 12.9716, "lng": 77.5946},
            },
        )
        assert resp.status_code == 500
    monkeypatch.undo()

    db = SessionLocal()
    try:
        assert db.query(Order).filter_by(customer_id=fx["customer_id"], idempotency_key=key).count() == 0
    finally:
        db.close()

    # 66. Rollback during history insertion failure on status update
    with TestClient(app) as client:
        ok_resp = client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": key},
            json={
                "restaurant_id": str(fx["restaurant_id"]),
                "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
                "delivery_location": {"lat": 12.9716, "lng": 77.5946},
            },
        )
        assert ok_resp.status_code == 201
        order_id = ok_resp.json()["id"]

    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        order.payment_status = PaymentStatus.SUCCEEDED
        db.commit()
    finally:
        db.close()

    original_add = Session.add

    def failing_history_add(self, instance):
        if isinstance(instance, OrderStatusHistory):
            raise RuntimeError("Simulated history insertion failure")
        return original_add(self, instance)

    monkeypatch.setattr(Session, "add", failing_history_add)
    with TestClient(app, raise_server_exceptions=False) as client:
        fail_status = client.post(
            f"/api/orders/{order_id}/status",
            headers={"Authorization": f"Bearer {fx['owner_token']}"},
            json={"status": "ACCEPTED"},
        )
        assert fail_status.status_code == 500
    monkeypatch.undo()

    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        assert order.status == OrderStatus.PLACED
        assert db.query(OrderStatusHistory).filter_by(order_id=order.id).count() == 1
    finally:
        db.close()
