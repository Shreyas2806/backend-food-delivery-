import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole


def _sign_and_send(client: TestClient, order_id: str, amount: float):
    payload = {"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": amount}}
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(settings.payment_webhook_secret.encode("utf-8"), ts.encode("ascii") + b"." + raw_body, hashlib.sha256).hexdigest()
    return client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"},
    )


def _seed_integration():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        c1 = User(name="IC1", email=f"pi-c1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        c2 = User(name="IC2", email=f"pi-c2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        o1 = User(name="IO1", email=f"pi-o1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        o2 = User(name="IO2", email=f"pi-o2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        r1 = User(name="IR1", email=f"pi-r1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        admin = User(name="IA", email=f"pi-a-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.ADMIN)
        db.add_all([c1, c2, o1, o2, r1, admin])
        db.flush()

        rest1 = Restaurant(user_id=o1.id, name="R1", latitude=12.9716, longitude=77.5946, is_active=True)
        rest2 = Restaurant(user_id=o2.id, name="R2", latitude=12.9716, longitude=77.5946, is_active=True)
        rider = Rider(user_id=r1.id, capacity=2, active_orders=0, is_available=True)
        db.add_all([rest1, rest2, rider])
        db.flush()

        item = MenuItem(restaurant_id=rest1.id, name="Thali", price=Decimal("300.00"), is_available=True)
        db.add(item)
        db.commit()

        return {
            "c1_token": create_access_token(c1.id, UserRole.CUSTOMER.value),
            "c2_token": create_access_token(c2.id, UserRole.CUSTOMER.value),
            "o1_token": create_access_token(o1.id, UserRole.RESTAURANT.value),
            "o2_token": create_access_token(o2.id, UserRole.RESTAURANT.value),
            "r1_token": create_access_token(r1.id, UserRole.RIDER.value),
            "admin_token": create_access_token(admin.id, UserRole.ADMIN.value),
            "rest1_id": rest1.id,
            "item_id": item.id,
        }
    finally:
        db.close()


def test_order_payment_lifecycle_and_retrieval_rbac(client: TestClient):
    fx = _seed_integration()
    order_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": f"pi-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["rest1_id"]),
            "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]
    assert order_resp.json()["payment_status"] == "PENDING"

    # Unpaid order cannot be accepted
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['o1_token']}"},
        json={"status": "ACCEPTED"},
    ).status_code == 409

    # Before payment retrieval
    p_before = client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['c1_token']}"})
    assert p_before.status_code == 200
    assert p_before.json()["payment_status"] == "PENDING"
    assert p_before.json()["paid_at"] is None

    # Signed payment webhook succeeds, preserves PLACED status
    wh = _sign_and_send(client, order_id, 300.0)
    assert wh.status_code == 200

    order_after = client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['c1_token']}"}).json()
    assert order_after["status"] == "PLACED"
    assert order_after["payment_status"] == "SUCCEEDED"
    assert order_after["total"] == 300.0

    # Owning restaurant can now accept; another restaurant cannot
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['o2_token']}"},
        json={"status": "ACCEPTED"},
    ).status_code == 403
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['o1_token']}"},
        json={"status": "ACCEPTED"},
    ).status_code == 200

    # 69-75. Payment status retrieval RBAC
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['c1_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['c2_token']}"}).status_code == 403
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['o1_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['o2_token']}"}).status_code == 403
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['r1_token']}"}).status_code == 403
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": f"Bearer {fx['admin_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}/payment", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_cancelled_and_delivered_orders_reject_payment(client: TestClient):
    fx = _seed_integration()
    o1 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": f"can-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["rest1_id"]),
            "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    ).json()["id"]

    # Cancel order then send late payment webhook -> 409 ORDER_CANCELLED, order stays CANCELLED
    assert client.post(
        f"/api/orders/{o1}/status",
        headers={"Authorization": f"Bearer {fx['c1_token']}"},
        json={"status": "CANCELLED", "reason": "Cancelled before paying"},
    ).status_code == 200

    late_wh = _sign_and_send(client, o1, 300.0)
    assert late_wh.status_code == 409
    assert late_wh.json()["error"]["code"] == "ORDER_CANCELLED"

    # Delivered order cannot be paid again
    o2 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": f"deliv-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["rest1_id"]),
            "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    ).json()["id"]

    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(o2))
        order.status = OrderStatus.DELIVERED
        db.commit()
    finally:
        db.close()

    deliv_wh = _sign_and_send(client, o2, 300.0)
    assert deliv_wh.status_code == 409
    assert deliv_wh.json()["error"]["code"] == "INVALID_ORDER_STATE"
