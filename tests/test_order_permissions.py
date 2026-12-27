import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole


def _seed_permission_fixtures():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        c1 = User(name="PC1", email=f"perm-c1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        c2 = User(name="PC2", email=f"perm-c2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        o1 = User(name="PO1", email=f"perm-o1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        o2 = User(name="PO2", email=f"perm-o2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        r1 = User(name="PR1", email=f"perm-r1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        r2 = User(name="PR2", email=f"perm-r2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        admin = User(name="PA", email=f"perm-a-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.ADMIN)
        rider_no_profile = User(name="RNP", email=f"perm-rnp-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        rest_no_profile = User(name="ONP", email=f"perm-onp-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([c1, c2, o1, o2, r1, r2, admin, rider_no_profile, rest_no_profile])
        db.flush()

        rest1 = Restaurant(user_id=o1.id, name="R1", latitude=12.9716, longitude=77.5946, is_active=True)
        rest2 = Restaurant(user_id=o2.id, name="R2", latitude=12.9716, longitude=77.5946, is_active=True)
        rider1 = Rider(user_id=r1.id, capacity=2, active_orders=0, is_available=True)
        rider2 = Rider(user_id=r2.id, capacity=2, active_orders=0, is_available=True)
        db.add_all([rest1, rest2, rider1, rider2])
        db.flush()

        item = MenuItem(restaurant_id=rest1.id, name="Burger", price=Decimal("120.00"), is_available=True)
        db.add(item)
        db.commit()

        return {
            "c1_token": create_access_token(c1.id, UserRole.CUSTOMER.value),
            "c2_token": create_access_token(c2.id, UserRole.CUSTOMER.value),
            "o1_token": create_access_token(o1.id, UserRole.RESTAURANT.value),
            "o2_token": create_access_token(o2.id, UserRole.RESTAURANT.value),
            "r1_token": create_access_token(r1.id, UserRole.RIDER.value),
            "r2_token": create_access_token(r2.id, UserRole.RIDER.value),
            "admin_token": create_access_token(admin.id, UserRole.ADMIN.value),
            "rider_no_profile_token": create_access_token(rider_no_profile.id, UserRole.RIDER.value),
            "rest_no_profile_token": create_access_token(rest_no_profile.id, UserRole.RESTAURANT.value),
            "rest1_id": rest1.id,
            "rider1_id": rider1.id,
            "item_id": item.id,
            "o1_id": o1.id,
            "r1_id": r1.id,
        }
    finally:
        db.close()


def test_order_access_and_transition_permissions(client: TestClient):
    fx = _seed_permission_fixtures()
    create_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['c1_token']}", "Idempotency-Key": f"perm-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["rest1_id"]),
            "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    order_id = create_resp.json()["id"]

    # Assign rider1
    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        order.rider_id = fx["rider1_id"]
        order.status = OrderStatus.READY
        order.payment_status = PaymentStatus.SUCCEEDED
        db.commit()
    finally:
        db.close()

    # 46-51: Retrieval permissions
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['c1_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['c2_token']}"}).status_code == 403
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['o1_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['o2_token']}"}).status_code == 403
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['r1_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['r2_token']}"}).status_code == 403
    assert client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['admin_token']}"}).status_code == 200
    assert client.get(f"/api/orders/{order_id}/history", headers={"Authorization": f"Bearer {fx['c2_token']}"}).status_code == 403

    # 52-53: Role transition permissions
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['c1_token']}"},
        json={"status": "READY"},
    ).status_code == 403
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['o1_token']}"},
        json={"status": "DELIVERED"},
    ).status_code == 403


def test_phase2_profile_404_and_admin_users_ids(client: TestClient):
    fx = _seed_permission_fixtures()

    assert client.get("/api/riders/me", headers={"Authorization": f"Bearer {fx['rider_no_profile_token']}"}).status_code == 404
    assert client.get("/api/restaurants/me", headers={"Authorization": f"Bearer {fx['rest_no_profile_token']}"}).status_code == 404

    admin_users = client.get("/api/admin/users?page=1&page_size=100", headers={"Authorization": f"Bearer {fx['admin_token']}"})
    assert admin_users.status_code == 200
    by_id = {u["id"]: u for u in admin_users.json()}
    assert by_id[str(fx["r1_id"])]["rider_id"] == str(fx["rider1_id"])
    assert by_id[str(fx["o1_id"])]["restaurant_id"] == str(fx["rest1_id"])
