import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.order_status_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole


def _seed_order_fixtures(active_restaurant: bool = True):
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        customer = User(
            name="Order Customer",
            email=f"ord-cust-{uid}@example.com",
            password_hash=hash_password("StrongPassword123"),
            role=UserRole.CUSTOMER,
        )
        owner = User(
            name="Order Owner",
            email=f"ord-owner-{uid}@example.com",
            password_hash=hash_password("StrongPassword123"),
            role=UserRole.RESTAURANT,
        )
        rider_user = User(
            name="Order Rider",
            email=f"ord-rider-{uid}@example.com",
            password_hash=hash_password("StrongPassword123"),
            role=UserRole.RIDER,
        )
        db.add_all([customer, owner, rider_user])
        db.flush()

        restaurant = Restaurant(
            user_id=owner.id,
            name=f"Bistro {uid}",
            latitude=12.9716,
            longitude=77.5946,
            is_active=active_restaurant,
        )
        rider = Rider(user_id=rider_user.id, capacity=2, active_orders=0, is_available=True)
        db.add_all([restaurant, rider])
        db.flush()

        item1 = MenuItem(restaurant_id=restaurant.id, name="Chicken Biryani", price=Decimal("250.00"), is_available=True)
        item2 = MenuItem(restaurant_id=restaurant.id, name="Coke", price=Decimal("50.00"), is_available=True)
        unavail = MenuItem(restaurant_id=restaurant.id, name="Special", price=Decimal("100.00"), is_available=False)
        db.add_all([item1, item2, unavail])
        db.commit()

        return {
            "customer_id": customer.id,
            "customer_token": create_access_token(customer.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "rider_token": create_access_token(rider_user.id, UserRole.RIDER.value),
            "restaurant_id": restaurant.id,
            "item1_id": item1.id,
            "item2_id": item2.id,
            "unavail_id": unavail.id,
        }
    finally:
        db.close()


def test_create_order_openapi_example(client: TestClient):
    schema = client.get("/openapi.json").json()
    request_schema = schema["components"]["schemas"]["CreateOrderRequest"]
    example = request_schema["example"]
    assert "menu_item_id" in example["items"][0]
    assert example["delivery_location"] == {"lat": 12.9716, "lng": 77.5946}


def test_create_order_success_and_history(client: TestClient):
    fx = _seed_order_fixtures()
    resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": f"k-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["restaurant_id"]),
            "items": [
                {"menu_item_id": str(fx["item1_id"]), "quantity": 2},
                {"menu_item_id": str(fx["item2_id"]), "quantity": 1},
            ],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
            "delivery_address": "Electronic City, Bengaluru",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "PLACED"
    assert body["payment_status"] == "PENDING"
    assert body["rider_id"] is None
    assert body["total"] == 550.0
    assert isinstance(body["total"], (int, float))
    assert len(body["items"]) == 2

    db = SessionLocal()
    try:
        history = db.query(OrderStatusHistory).filter_by(order_id=uuid.UUID(body["id"])).all()
        assert len(history) == 1
        assert history[0].previous_status is None
        assert history[0].new_status.value == "PLACED"
    finally:
        db.close()


def test_order_creation_role_and_validation_rejections(client: TestClient):
    fx = _seed_order_fixtures()
    other_fx = _seed_order_fixtures()
    inactive_fx = _seed_order_fixtures(active_restaurant=False)

    valid_payload = {
        "restaurant_id": str(fx["restaurant_id"]),
        "items": [{"menu_item_id": str(fx["item1_id"]), "quantity": 1}],
        "delivery_location": {"lat": 12.9716, "lng": 77.5946},
    }

    # Unauthenticated
    assert client.post("/api/orders", headers={"Idempotency-Key": "k1"}, json=valid_payload).status_code == 401
    # Rider cannot create customer order
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['rider_token']}", "Idempotency-Key": "k2"},
        json=valid_payload,
    ).status_code == 403
    # Restaurant cannot create customer order
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['owner_token']}", "Idempotency-Key": "k3"},
        json=valid_payload,
    ).status_code == 403

    # Invalid restaurant
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k4"},
        json={**valid_payload, "restaurant_id": str(uuid.uuid4())},
    ).status_code == 404

    # Inactive restaurant
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k5"},
        json={
            "restaurant_id": str(inactive_fx["restaurant_id"]),
            "items": [{"menu_item_id": str(inactive_fx["item1_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    ).status_code == 409

    # Empty items
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k6"},
        json={**valid_payload, "items": []},
    ).status_code == 422

    # Negative and zero quantity
    for bad_qty in (0, -2):
        assert client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": f"kq-{bad_qty}"},
            json={**valid_payload, "items": [{"menu_item_id": str(fx["item1_id"]), "quantity": bad_qty}]},
        ).status_code == 422

    # Unavailable item
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k7"},
        json={**valid_payload, "items": [{"menu_item_id": str(fx["unavail_id"]), "quantity": 1}]},
    ).status_code == 409

    # Mixed restaurant items
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k8"},
        json={
            **valid_payload,
            "items": [
                {"menu_item_id": str(fx["item1_id"]), "quantity": 1},
                {"menu_item_id": str(other_fx["item1_id"]), "quantity": 1},
            ],
        },
    ).status_code == 400

    # Invalid delivery coordinates
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k9"},
        json={**valid_payload, "delivery_location": {"lat": 95.0, "lng": 77.5946}},
    ).status_code == 422

    # Customer cannot manipulate total or status
    assert client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": "k10"},
        json={**valid_payload, "total": 1.00},
    ).status_code == 422


def test_order_listing_and_health(client: TestClient):
    fx = _seed_order_fixtures()
    client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": f"l1-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["restaurant_id"]),
            "items": [{"menu_item_id": str(fx["item1_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )

    cust_list = client.get("/api/orders?status=PLACED&page=1&page_size=10", headers={"Authorization": f"Bearer {fx['customer_token']}"})
    assert cust_list.status_code == 200
    assert len(cust_list.json()) >= 1

    rest_list = client.get(
        f"/api/restaurants/{fx['restaurant_id']}/orders",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
    )
    assert rest_list.status_code == 200
    assert len(rest_list.json()) >= 1

    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
