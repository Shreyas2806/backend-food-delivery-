import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.order_item import OrderItem
from app.models.order_status_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole


def _seed_idempotency_fixtures():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        c1 = User(name="C1", email=f"idem-c1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        c2 = User(name="C2", email=f"idem-c2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="O", email=f"idem-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([c1, c2, owner])
        db.flush()
        rest = Restaurant(user_id=owner.id, name="Idem Cafe", latitude=12.9716, longitude=77.5946, is_active=True)
        db.add(rest)
        db.flush()
        item1 = MenuItem(restaurant_id=rest.id, name="Dosa", price=Decimal("100.00"), is_available=True)
        item2 = MenuItem(restaurant_id=rest.id, name="Coffee", price=Decimal("40.00"), is_available=True)
        db.add_all([item1, item2])
        db.commit()
        return {
            "c1_token": create_access_token(c1.id, UserRole.CUSTOMER.value),
            "c2_token": create_access_token(c2.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "restaurant_id": rest.id,
            "item1_id": item1.id,
            "item2_id": item2.id,
        }
    finally:
        db.close()


def test_idempotency_rules(client: TestClient):
    fx = _seed_idempotency_fixtures()
    payload = {
        "restaurant_id": str(fx["restaurant_id"]),
        "items": [
            {"menu_item_id": str(fx["item1_id"]), "quantity": 2},
            {"menu_item_id": str(fx["item2_id"]), "quantity": 1},
        ],
        "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        "delivery_address": "Indiranagar",
    }

    # Missing Idempotency-Key
    missing = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}"}, json=payload)
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"

    key = f"idem-{uuid.uuid4().hex}"
    first = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=payload)
    assert first.status_code == 201
    order_id = first.json()["id"]

    # Same key, same payload -> 200 and same order
    retry = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=payload)
    assert retry.status_code == 200
    assert retry.json()["id"] == order_id

    # Reordered items -> same fingerprint -> 200 and same order
    reordered = {
        **payload,
        "items": [
            {"menu_item_id": str(fx["item2_id"]), "quantity": 1},
            {"menu_item_id": str(fx["item1_id"]), "quantity": 2},
        ],
    }
    reordered_resp = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=reordered)
    assert reordered_resp.status_code == 200
    assert reordered_resp.json()["id"] == order_id

    # Same key, different payload -> 409
    diff_payload = {
        **payload,
        "items": [{"menu_item_id": str(fx["item1_id"]), "quantity": 3}],
    }
    conflict = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=diff_payload)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    # Different customer, same key -> 201 new order
    other_cust = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c2_token']}", "Idempotency-Key": key}, json=payload)
    assert other_cust.status_code == 201
    assert other_cust.json()["id"] != order_id

    # Different key, same customer, same payload -> 201 new order
    other_key = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": f"{key}-2"}, json=payload)
    assert other_key.status_code == 201
    assert other_key.json()["id"] != order_id

    # Verify no duplicate items or history on original order
    db = SessionLocal()
    try:
        assert db.query(OrderItem).filter_by(order_id=uuid.UUID(order_id)).count() == 2
        assert db.query(OrderStatusHistory).filter_by(order_id=uuid.UUID(order_id)).count() == 1
    finally:
        db.close()


def test_failed_transaction_allows_retry_and_price_change_retry(client: TestClient):
    fx = _seed_idempotency_fixtures()

    # Make item1 unavailable first
    client.patch(
        f"/api/restaurants/{fx['restaurant_id']}/menu/{fx['item1_id']}",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"is_available": False},
    )

    key = f"retry-{uuid.uuid4().hex}"
    payload = {
        "restaurant_id": str(fx["restaurant_id"]),
        "items": [{"menu_item_id": str(fx["item1_id"]), "quantity": 1}],
        "delivery_location": {"lat": 12.9716, "lng": 77.5946},
    }
    failed = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=payload)
    assert failed.status_code == 409

    # Re-enable item and retry with same key -> succeeds
    client.patch(
        f"/api/restaurants/{fx['restaurant_id']}/menu/{fx['item1_id']}",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"is_available": True},
    )
    succeeded = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=payload)
    assert succeeded.status_code == 201
    original_total = succeeded.json()["total"]
    original_id = succeeded.json()["id"]

    # Change menu price, then retry original request -> returns original order & original price
    client.patch(
        f"/api/restaurants/{fx['restaurant_id']}/menu/{fx['item1_id']}",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"price": 999.00},
    )
    after_price_change = client.post("/api/orders", headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": key}, json=payload)
    assert after_price_change.status_code == 200
    assert after_price_change.json()["id"] == original_id
    assert after_price_change.json()["total"] == original_total
