import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.order import Order, PaymentStatus
from app.models.order_status_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole


def _seed_status_fixtures():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        customer = User(name="SC", email=f"st-c-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="SO", email=f"st-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        rider_user = User(name="SR", email=f"st-r-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        admin = User(name="SA", email=f"st-a-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.ADMIN)
        db.add_all([customer, owner, rider_user, admin])
        db.flush()

        rest = Restaurant(user_id=owner.id, name="Status Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        rider = Rider(user_id=rider_user.id, capacity=2, active_orders=0, is_available=True)
        db.add_all([rest, rider])
        db.flush()

        item = MenuItem(restaurant_id=rest.id, name="Thali", price=Decimal("150.00"), is_available=True)
        db.add(item)
        db.commit()

        return {
            "customer_token": create_access_token(customer.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "rider_token": create_access_token(rider_user.id, UserRole.RIDER.value),
            "admin_token": create_access_token(admin.id, UserRole.ADMIN.value),
            "restaurant_id": rest.id,
            "rider_id": rider.id,
            "item_id": item.id,
        }
    finally:
        db.close()


def _create_order(client: TestClient, fx: dict) -> str:
    resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['customer_token']}", "Idempotency-Key": f"st-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["restaurant_id"]),
            "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def _mark_paid_and_assign_rider(order_id: str, rider_id: uuid.UUID | None = None):
    db = SessionLocal()
    try:
        order = db.get(Order, uuid.UUID(order_id))
        order.payment_status = PaymentStatus.SUCCEEDED
        if rider_id is not None:
            order.rider_id = rider_id
        db.commit()
    finally:
        db.close()


def test_full_order_lifecycle_and_illegal_transitions(client: TestClient):
    fx = _seed_status_fixtures()
    order_id = _create_order(client, fx)

    # Unpaid PLACED -> ACCEPTED rejected with 409 PAYMENT_REQUIRED
    unpaid_accept = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "ACCEPTED"},
    )
    assert unpaid_accept.status_code == 409
    assert unpaid_accept.json()["error"]["code"] == "PAYMENT_REQUIRED"

    # Illegal PLACED -> DELIVERED rejected with 409
    db_rider_assign = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['rider_token']}"},
        json={"status": "DELIVERED"},
    )
    assert db_rider_assign.status_code == 403  # rider not assigned yet

    _mark_paid_and_assign_rider(order_id, fx["rider_id"])

    # Illegal PLACED -> DELIVERED by assigned rider -> 409
    illegal_jump = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['rider_token']}"},
        json={"status": "DELIVERED"},
    )
    assert illegal_jump.status_code == 409
    assert illegal_jump.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    # PLACED -> ACCEPTED
    acc = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "ACCEPTED"},
    )
    assert acc.status_code == 200
    assert acc.json()["status"] == "ACCEPTED"

    # Repeated ACCEPTED creates no duplicate history
    acc_repeat = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "ACCEPTED"},
    )
    assert acc_repeat.status_code == 200

    # ACCEPTED -> READY
    rdy = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "READY"},
    )
    assert rdy.status_code == 200

    # READY -> PLACED rejected
    backwards = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['customer_token']}"},
        json={"status": "PLACED"},
    )
    assert backwards.status_code == 403

    # READY -> PICKED_UP
    picked = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['rider_token']}"},
        json={"status": "PICKED_UP"},
    )
    assert picked.status_code == 200

    # Cancellation after pickup rejected
    cancel_picked = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['admin_token']}"},
        json={"status": "CANCELLED", "reason": "Too late"},
    )
    assert cancel_picked.status_code == 409

    # PICKED_UP -> DELIVERED
    delivered = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['rider_token']}"},
        json={"status": "DELIVERED"},
    )
    assert delivered.status_code == 200

    # DELIVERED -> CANCELLED rejected
    cancel_deliv = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['admin_token']}"},
        json={"status": "CANCELLED", "reason": "Post delivery"},
    )
    assert cancel_deliv.status_code == 409

    # Verify timestamps and exact 5 history entries
    detail = client.get(f"/api/orders/{order_id}", headers={"Authorization": f"Bearer {fx['customer_token']}"}).json()
    for ts in ("accepted_at", "ready_at", "picked_up_at", "delivered_at"):
        assert detail[ts] is not None

    hist = client.get(f"/api/orders/{order_id}/history", headers={"Authorization": f"Bearer {fx['customer_token']}"}).json()
    assert [h["new_status"] for h in hist["history"]] == ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"]


def test_cancellation_rules_and_payment_preservation(client: TestClient):
    fx = _seed_status_fixtures()

    # 55. Customer cancels own PLACED order
    o1 = _create_order(client, fx)
    c1 = client.post(
        f"/api/orders/{o1}/status",
        headers={"Authorization": f"Bearer {fx['customer_token']}"},
        json={"status": "CANCELLED", "reason": "Changed mind"},
    )
    assert c1.status_code == 200
    assert c1.json()["status"] == "CANCELLED"
    assert c1.json()["cancellation_reason"] == "Changed mind"

    # CANCELLED -> ACCEPTED rejected
    reopen = client.post(
        f"/api/orders/{o1}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "ACCEPTED"},
    )
    assert reopen.status_code == 409

    # 56, 57, 59, 60. Paid order accepted -> customer cannot cancel, restaurant cancels with reason, payment stays SUCCEEDED
    o2 = _create_order(client, fx)
    _mark_paid_and_assign_rider(o2)
    assert client.post(
        f"/api/orders/{o2}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "ACCEPTED"},
    ).status_code == 200

    cust_cancel_accepted = client.post(
        f"/api/orders/{o2}/status",
        headers={"Authorization": f"Bearer {fx['customer_token']}"},
        json={"status": "CANCELLED"},
    )
    assert cust_cancel_accepted.status_code == 409

    # Restaurant cancel without reason -> 400
    no_reason = client.post(
        f"/api/orders/{o2}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "CANCELLED"},
    )
    assert no_reason.status_code == 400

    rest_cancel = client.post(
        f"/api/orders/{o2}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "CANCELLED", "reason": "Kitchen closed early"},
    )
    assert rest_cancel.status_code == 200
    assert rest_cancel.json()["status"] == "CANCELLED"
    assert rest_cancel.json()["payment_status"] == "SUCCEEDED"
    assert rest_cancel.json()["cancellation_reason"] == "Kitchen closed early"
