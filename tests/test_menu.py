import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole


def _create_restaurant_owner(email_prefix: str) -> tuple[User, Restaurant, str]:
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        user = User(
            name=f"Owner {uid}",
            email=f"{email_prefix}-{uid}@example.com",
            password_hash=hash_password("StrongPassword123"),
            role=UserRole.RESTAURANT,
        )
        db.add(user)
        db.flush()
        restaurant = Restaurant(
            user_id=user.id,
            name=f"Kitchen {uid}",
            latitude=12.9716,
            longitude=77.5946,
            is_active=True,
        )
        db.add(restaurant)
        db.commit()
        db.refresh(user)
        db.refresh(restaurant)
        token = create_access_token(user.id, user.role.value)
        return user, restaurant, token
    finally:
        db.close()


def _create_customer(email_prefix: str) -> tuple[User, str]:
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        user = User(
            name=f"Customer {uid}",
            email=f"{email_prefix}-{uid}@example.com",
            password_hash=hash_password("StrongPassword123"),
            role=UserRole.CUSTOMER,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user, create_access_token(user.id, user.role.value)
    finally:
        db.close()


def test_menu_crud_permissions_and_filtering(client: TestClient):
    _, rest1, rest1_token = _create_restaurant_owner("menu-r1")
    _, rest2, rest2_token = _create_restaurant_owner("menu-r2")
    _, cust_token = _create_customer("menu-cust")

    # 1. Restaurant creates menu item
    create_resp = client.post(
        f"/api/restaurants/{rest1.id}/menu",
        headers={"Authorization": f"Bearer {rest1_token}"},
        json={
            "name": "Chicken Biryani",
            "description": "Hyderabadi chicken biryani",
            "price": 250.00,
            "is_available": True,
        },
    )
    assert create_resp.status_code == 201
    item_data = create_resp.json()
    assert item_data["name"] == "Chicken Biryani"
    assert item_data["price"] == 250.0

    # 2. Customer cannot create menu item
    cust_resp = client.post(
        f"/api/restaurants/{rest1.id}/menu",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={"name": "Unauthorized Item", "price": 100.00},
    )
    assert cust_resp.status_code == 403

    # 3. Restaurant cannot modify another restaurant's menu
    other_patch = client.patch(
        f"/api/restaurants/{rest1.id}/menu/{item_data['id']}",
        headers={"Authorization": f"Bearer {rest2_token}"},
        json={"price": 300.00},
    )
    assert other_patch.status_code == 403

    # 4. Negative price rejected
    neg_resp = client.post(
        f"/api/restaurants/{rest1.id}/menu",
        headers={"Authorization": f"Bearer {rest1_token}"},
        json={"name": "Freebie", "price": -10.00},
    )
    assert neg_resp.status_code == 422

    # 5. Unavailable menu items excluded
    unavail_resp = client.post(
        f"/api/restaurants/{rest1.id}/menu",
        headers={"Authorization": f"Bearer {rest1_token}"},
        json={"name": "Sold Out Dish", "price": 120.00, "is_available": False},
    )
    assert unavail_resp.status_code == 201

    menu_list = client.get(f"/api/restaurants/{rest1.id}/menu")
    assert menu_list.status_code == 200
    names = [m["name"] for m in menu_list.json()]
    assert "Chicken Biryani" in names
    assert "Sold Out Dish" not in names

    # Invalid restaurant returns 404
    assert client.get(f"/api/restaurants/{uuid.uuid4()}/menu").status_code == 404


def test_menu_price_update_preserves_order_snapshot(client: TestClient):
    _, rest, rest_token = _create_restaurant_owner("snap-r")
    _, cust_token = _create_customer("snap-c")

    item_resp = client.post(
        f"/api/restaurants/{rest.id}/menu",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Paneer Tikka", "price": 200.00, "is_available": True},
    )
    item_id = item_resp.json()["id"]

    order_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": f"snap-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(rest.id),
            "items": [{"menu_item_id": item_id, "quantity": 2}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]
    assert order_resp.json()["total"] == 400.0

    # Update menu price
    patch_resp = client.patch(
        f"/api/restaurants/{rest.id}/menu/{item_id}",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"price": 350.00},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["price"] == 350.0

    # Existing order snapshot must retain original price
    fetched = client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {cust_token}"})
    assert fetched.status_code == 200
    assert fetched.json()["total"] == 400.0
    assert fetched.json()["items"][0]["unit_price"] == 200.0


def test_evaluation_restaurant_receives_default_menu(client: TestClient):
    resp = client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    assert resp.status_code == 200
    restaurant_id = resp.json()["restaurants"][0]["id"]
    menu_resp = client.get(f"/api/restaurants/{restaurant_id}/menu")
    assert menu_resp.status_code == 200
    menu_names = {item["name"] for item in menu_resp.json()}
    assert {"Chicken Biryani", "Veg Biryani", "Paneer Butter Masala", "Coke"}.issubset(menu_names)
