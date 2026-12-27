import time
import uuid
from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.config import settings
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
from app.workers.offer_expiration_worker import expire_pending_offers


def test_offer_expiration_and_automatic_reassignment(client: TestClient, monkeypatch):
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        cust = User(name="EC", email=f"ec-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="EO", email=f"eo-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        ru1 = User(name="ER1", email=f"er1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        ru2 = User(name="ER2", email=f"er2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add_all([cust, owner, ru1, ru2])
        db.flush()

        rest = Restaurant(user_id=owner.id, name="Exp Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        r1 = Rider(user_id=ru1.id, capacity=2, is_available=True)
        r2 = Rider(user_id=ru2.id, capacity=2, is_available=True)
        db.add_all([rest, r1, r2])
        db.flush()

        item = MenuItem(restaurant_id=rest.id, name="Pulao", price=Decimal("150.00"), is_available=True)
        db.add(item)
        db.commit()

        cust_token = create_access_token(cust.id, UserRole.CUSTOMER.value)
        r1_id, r1_token = r1.id, create_access_token(ru1.id, UserRole.RIDER.value)
        r2_id, r2_token = r2.id, create_access_token(ru2.id, UserRole.RIDER.value)
        rest_id, item_id = rest.id, item.id
    finally:
        db.close()

    assert client.post(
        f"/api/riders/{r1_id}/location",
        headers={"Authorization": f"Bearer {r1_token}"},
        json={"lat": 12.9720, "lng": 77.5946},
    ).status_code == 200
    assert client.post(
        f"/api/riders/{r2_id}/location",
        headers={"Authorization": f"Bearer {r2_token}"},
        json={"lat": 12.9750, "lng": 77.5946},
    ).status_code == 200

    o_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": f"exp2-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(rest_id),
            "items": [{"menu_item_id": str(item_id), "quantity": 1}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    order_id = uuid.UUID(o_resp.json()["id"])

    # Verify default 30s expiration window
    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        order.payment_status = PaymentStatus.SUCCEEDED
        order.status = OrderStatus.READY
        db.commit()

        offer1 = dispatch_order_by_id(db, get_redis_client(), order_id)
        assert offer1 is not None
        assert offer1.rider_id == r1_id
        assert (offer1.expires_at - offer1.offered_at) == timedelta(seconds=30)

        # Simulate short timeout for fast test execution
        offer1.expires_at = offer1.offered_at + timedelta(seconds=1)
        db.commit()
        offer1_id = offer1.id
    finally:
        db.close()

    time.sleep(1.2)

    db = SessionLocal()
    try:
        expired_count = expire_pending_offers(db)
        assert expired_count >= 1
        assert db.get(DeliveryOffer, offer1_id).status == OfferStatus.EXPIRED

        # Next nearest rider (r2) receives offer2
        offer2 = dispatch_order_by_id(db, get_redis_client(), order_id)
        assert offer2 is not None
        assert offer2.rider_id == r2_id
        assert offer2.attempt_number == 2
    finally:
        db.close()

    # Previous rider cannot accept expired offer1
    assert client.post(
        f"/api/riders/{r1_id}/offers/{offer1_id}/accept",
        headers={"Authorization": f"Bearer {r1_token}"},
    ).status_code == 409
