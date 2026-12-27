import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.redis import get_redis_client
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.delivery_offer import DeliveryOffer, OfferStatus
from app.models.dispatch_outbox import DispatchOutbox
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.dispatch_service import dispatch_order_by_id


def _seed_offers():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        cust = User(name="OC", email=f"oc-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="OO", email=f"oo-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        ru1 = User(name="OR1", email=f"or1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        ru2 = User(name="OR2", email=f"or2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add_all([cust, owner, ru1, ru2])
        db.flush()

        rest = Restaurant(user_id=owner.id, name="Offer Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        r1 = Rider(user_id=ru1.id, capacity=2, is_available=True)
        r2 = Rider(user_id=ru2.id, capacity=2, is_available=True)
        db.add_all([rest, r1, r2])
        db.flush()

        item = MenuItem(restaurant_id=rest.id, name="Idli", price=Decimal("80.00"), is_available=True)
        db.add(item)
        db.commit()

        return {
            "cust_token": create_access_token(cust.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "r1_id": r1.id,
            "r1_token": create_access_token(ru1.id, UserRole.RIDER.value),
            "r2_id": r2.id,
            "r2_token": create_access_token(ru2.id, UserRole.RIDER.value),
            "rest_id": rest.id,
            "item_id": item.id,
        }
    finally:
        db.close()


def test_offer_retrieval_permissions_and_rejection(client: TestClient):
    fx = _seed_offers()
    assert client.post(
        f"/api/riders/{fx['r1_id']}/location",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
        json={"lat": 12.9720, "lng": 77.5946},
    ).status_code == 200
    assert client.post(
        f"/api/riders/{fx['r2_id']}/location",
        headers={"Authorization": f"Bearer {fx['r2_token']}"},
        json={"lat": 12.9750, "lng": 77.5946},
    ).status_code == 200

    # Empty offer list
    empty_resp = client.get(f"/api/riders/{fx['r1_id']}/offers", headers={"Authorization": f"Bearer {fx['r1_token']}"})
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"offers": []}

    # Permissions
    assert client.get(f"/api/riders/{fx['r1_id']}/offers").status_code == 401
    assert client.get(f"/api/riders/{fx['r1_id']}/offers", headers={"Authorization": f"Bearer {fx['cust_token']}"}).status_code == 403
    assert client.get(f"/api/riders/{fx['r1_id']}/offers", headers={"Authorization": f"Bearer {fx['owner_token']}"}).status_code == 403
    assert client.get(f"/api/riders/{fx['r1_id']}/offers", headers={"Authorization": f"Bearer {fx['r2_token']}"}).status_code == 403

    # Create READY order
    o_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['cust_token']}", "Idempotency-Key": f"off-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(fx["rest_id"]),
            "items": [{"menu_item_id": str(fx["item_id"]), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    order_id = uuid.UUID(o_resp.json()["id"])

    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        order.payment_status = PaymentStatus.SUCCEEDED
        order.status = OrderStatus.READY
        db.commit()
        offer = dispatch_order_by_id(db, get_redis_client(), order_id)
        assert offer is not None
        assert offer.rider_id == fx["r1_id"]
        offer_id = offer.id
    finally:
        db.close()

    # Rider 1 sees pending offer
    list_resp = client.get(f"/api/riders/{fx['r1_id']}/offers", headers={"Authorization": f"Bearer {fx['r1_token']}"})
    assert list_resp.status_code == 200
    assert list_resp.json() == {"offers": [{"offer_id": str(offer_id), "order_id": str(order_id)}]}

    # Rider 1 rejects offer -> enqueues redispatch to Rider 2
    rej_resp = client.post(
        f"/api/riders/{fx['r1_id']}/offers/{offer_id}/reject",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
        json={"reason": "Too far"},
    )
    assert rej_resp.status_code == 200
    assert rej_resp.json()["status"] == "REJECTED"

    # Rejected offer excluded from GET
    assert client.get(f"/api/riders/{fx['r1_id']}/offers", headers={"Authorization": f"Bearer {fx['r1_token']}"}).json() == {"offers": []}

    db = SessionLocal()
    try:
        assert db.query(DispatchOutbox).filter_by(aggregate_id=order_id, event_type="ORDER_REDISPATCH").count() == 1
        offer2 = dispatch_order_by_id(db, get_redis_client(), order_id)
        assert offer2 is not None
        assert offer2.rider_id == fx["r2_id"]
        assert offer2.attempt_number == 2
    finally:
        db.close()
