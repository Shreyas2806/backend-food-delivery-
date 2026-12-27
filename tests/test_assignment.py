import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.redis import get_redis_client
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.delivery_offer import DeliveryOffer, OfferStatus
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.dispatch_service import dispatch_order_by_id


def _seed_assignment():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        cust = User(name="AC", email=f"ac-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="AO", email=f"ao-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        ru1 = User(name="AR1", email=f"ar1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        ru2 = User(name="AR2", email=f"ar2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add_all([cust, owner, ru1, ru2])
        db.flush()

        rest = Restaurant(user_id=owner.id, name="Assign Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        r1 = Rider(user_id=ru1.id, capacity=2, active_orders=0, is_available=True)
        r2 = Rider(user_id=ru2.id, capacity=2, active_orders=0, is_available=True)
        db.add_all([rest, r1, r2])
        db.flush()

        item = MenuItem(restaurant_id=rest.id, name="Dosa", price=Decimal("100.00"), is_available=True)
        db.add(item)
        db.commit()

        return {
            "cust_token": create_access_token(cust.id, UserRole.CUSTOMER.value),
            "r1_id": r1.id,
            "r1_token": create_access_token(ru1.id, UserRole.RIDER.value),
            "r2_id": r2.id,
            "r2_token": create_access_token(ru2.id, UserRole.RIDER.value),
            "rest_id": rest.id,
            "item_id": item.id,
        }
    finally:
        db.close()


def test_offer_acceptance_and_idempotent_retry(client: TestClient):
    fx = _seed_assignment()
    assert client.post(
        f"/api/riders/{fx['r1_id']}/location",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
        json={"lat": 12.9720, "lng": 77.5946},
    ).status_code == 200

    o_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['cust_token']}", "Idempotency-Key": f"acc-{uuid.uuid4().hex}"},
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
        offer_id = offer.id
    finally:
        db.close()

    # Other rider cannot accept
    assert client.post(
        f"/api/riders/{fx['r2_id']}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {fx['r2_token']}"},
    ).status_code == 403

    # Missing offer -> 404
    assert client.post(
        f"/api/riders/{fx['r1_id']}/offers/{uuid.uuid4()}/accept",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
    ).status_code == 404

    # Valid acceptance
    acc1 = client.post(
        f"/api/riders/{fx['r1_id']}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
    )
    assert acc1.status_code == 200
    body1 = acc1.json()
    assert body1["offer_status"] == "ACCEPTED"
    assert body1["order_status"] == "READY"
    assert body1["active_orders"] == 1

    # Duplicate acceptance is idempotent and does not increment active_orders twice
    acc2 = client.post(
        f"/api/riders/{fx['r1_id']}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
    )
    assert acc2.status_code == 200
    assert acc2.json()["active_orders"] == 1

    db = SessionLocal()
    try:
        assert db.get(Order, order_id).rider_id == fx["r1_id"]
        assert db.get(Rider, fx["r1_id"]).active_orders == 1
        assert db.get(DeliveryOffer, offer_id).status == OfferStatus.ACCEPTED
    finally:
        db.close()


def test_expired_offer_cannot_be_accepted(client: TestClient):
    fx = _seed_assignment()
    assert client.post(
        f"/api/riders/{fx['r1_id']}/location",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
        json={"lat": 12.9720, "lng": 77.5946},
    ).status_code == 200

    o_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['cust_token']}", "Idempotency-Key": f"exp-{uuid.uuid4().hex}"},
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
        offer.offered_at = datetime.now(timezone.utc) - timedelta(seconds=31)
        offer.expires_at = offer.offered_at + timedelta(seconds=30)
        db.commit()
        offer_id = offer.id
    finally:
        db.close()

    resp = client.post(
        f"/api/riders/{fx['r1_id']}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {fx['r1_token']}"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "OFFER_EXPIRED"
