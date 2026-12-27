import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.redis import get_redis_client
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.delivery_offer import DeliveryOffer, OfferStatus
from app.models.dispatch_outbox import DispatchOutbox, OutboxStatus
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.dispatch_service import dispatch_order_by_id
from app.workers.outbox_worker import publish_pending_outbox_events


def _seed_dispatch():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        cust = User(name="DC", email=f"dc-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="DO", email=f"do-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([cust, owner])
        db.flush()
        rest = Restaurant(user_id=owner.id, name="D Kitchen", latitude=12.9716, longitude=77.5946, is_active=True)
        db.add(rest)
        db.flush()
        item = MenuItem(restaurant_id=rest.id, name="Biryani", price=Decimal("250.00"), is_available=True)
        db.add(item)

        riders = {}
        for label, active, avail, cap, act in [
            ("near_ok", True, True, 2, 0),
            ("full_cap", True, True, 2, 2),
            ("offline", True, True, 2, 0),
            ("unavail", True, False, 2, 0),
            ("far_ok", True, True, 2, 0),
        ]:
            u = User(name=label, email=f"d-{label}-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER, is_active=active)
            db.add(u)
            db.flush()
            r = Rider(user_id=u.id, capacity=cap, active_orders=act, is_available=avail)
            db.add(r)
            db.flush()
            riders[label] = (r.id, create_access_token(u.id, UserRole.RIDER.value))

        db.commit()
        return {
            "cust_token": create_access_token(cust.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "rest_id": rest.id,
            "item_id": item.id,
            "riders": riders,
        }
    finally:
        db.close()


def test_ready_creates_outbox_and_dispatches_nearest_eligible_rider(client: TestClient):
    fx = _seed_dispatch()
    coords = {
        "near_ok": (12.9740, 77.5946),
        "full_cap": (12.9720, 77.5946),
        "unavail": (12.9725, 77.5946),
        "far_ok": (12.9800, 77.5946),
    }
    for label, (lat, lng) in coords.items():
        rid, tok = fx["riders"][label]
        assert client.post(
            f"/api/riders/{rid}/location",
            headers={"Authorization": f"Bearer {tok}"},
            json={"lat": lat, "lng": lng},
        ).status_code == 200

    # Create & pay order, accept & mark READY
    o_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {fx['cust_token']}", "Idempotency-Key": f"disp-{uuid.uuid4().hex}"},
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
        db.commit()
    finally:
        db.close()

    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "ACCEPTED"},
    ).status_code == 200

    # Dispatch before READY does nothing
    db = SessionLocal()
    try:
        assert dispatch_order_by_id(db, get_redis_client(), order_id) is None
    finally:
        db.close()

    # Mark READY -> inserts outbox event
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {fx['owner_token']}"},
        json={"status": "READY"},
    ).status_code == 200

    db = SessionLocal()
    try:
        outbox = db.query(DispatchOutbox).filter_by(aggregate_id=order_id, event_type="ORDER_READY").one()
        assert outbox.status == OutboxStatus.PENDING
    finally:
        db.close()

    # Outbox publisher publishes to RabbitMQ
    published = publish_pending_outbox_events(batch_size=50)
    assert published >= 1

    # Dispatch creates offer for near_ok (skipping closer full_cap & unavail)
    db = SessionLocal()
    try:
        offer = dispatch_order_by_id(db, get_redis_client(), order_id)
        assert offer is not None
        assert offer.rider_id == fx["riders"]["near_ok"][0]
        assert offer.status == OfferStatus.PENDING
        assert offer.attempt_number == 1

        # Duplicate dispatch creates no duplicate offer
        assert dispatch_order_by_id(db, get_redis_client(), order_id) is None
        assert db.query(DeliveryOffer).filter_by(order_id=order_id).count() == 1
    finally:
        db.close()
