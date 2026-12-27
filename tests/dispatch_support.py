import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select, text

from app.core.redis import get_redis_client, rider_online_key, riders_geo_key
from app.core.security import create_access_token
from app.database import SessionLocal
from app.models import DeliveryOffer, OfferStatus, Order, OrderStatus, PaymentStatus, Restaurant, Rider, User, UserRole
from app.services.dispatch_locks import db_now
from app.services.dispatch_service import dispatch_order_by_id


def seed(count=1, capacity=2, distances=(.001,), status=OrderStatus.READY):
    # The session fixture rejects non-test databases before any test runs.
    with SessionLocal() as db:
        db.execute(text("TRUNCATE users, dispatch_outbox CASCADE"))

        def user(role):
            value = User(name="Dispatch", role=role, email=f"{uuid4()}@example.org")
            db.add(value)
            db.flush()
            return value

        customer, owner = user(UserRole.CUSTOMER), user(UserRole.RESTAURANT)
        restaurant = Restaurant(user_id=owner.id, name="Kitchen", latitude=13, longitude=77)
        db.add(restaurant)
        db.flush()
        riders = []
        for distance in distances:
            actor = user(UserRole.RIDER)
            rider = Rider(user_id=actor.id, capacity=capacity)
            db.add(rider)
            db.flush()
            riders.append(rider)
            online(rider.id, distance)
        orders = [Order(customer_id=customer.id, restaurant_id=restaurant.id,
                        total=10, delivery_latitude=13, delivery_longitude=77, request_hash="a"*64,
                        idempotency_key=str(uuid4()), status=status, payment_status=PaymentStatus.SUCCEEDED,
                        ready_at=db_now(db) if status == OrderStatus.READY else None) for _ in range(count)]
        db.add_all(orders)
        db.commit()
        return SimpleNamespace(riders=riders, orders=orders, owner=owner, restaurant=restaurant,
                               rider=riders[0], order=orders[0])


def online(rider_id, distance=.001):
    redis = get_redis_client()
    redis.geoadd(riders_geo_key(), (77, 13 + distance, str(rider_id)))
    redis.set(rider_online_key(rider_id), "1", ex=60)


def headers(actor):
    role = UserRole.RIDER if isinstance(actor, Rider) else actor.role
    uid = actor.user_id if isinstance(actor, Rider) else actor.id
    return {"Authorization": "Bearer " + create_access_token(uid, role.value)}


def dispatch(order):
    with SessionLocal() as db:
        return dispatch_order_by_id(db, get_redis_client(), order.id)


def respond(client, rider, offer, action="accept"):
    return client.post(f"/api/riders/{rider.id}/offers/{offer.id}/{action}", headers=headers(rider))


def deliver(client, rider, order, status):
    return client.post(f"/api/orders/{order.id}/status", headers=headers(rider), json={"status": status})


def expire(offer, seconds=-1):
    with SessionLocal() as db:
        row = db.get(DeliveryOffer, offer.id)
        row.expires_at = db_now(db) + timedelta(seconds=seconds)
        row.offered_at = row.expires_at - timedelta(seconds=30)
        db.commit()


def race(*functions):
    barrier = Barrier(len(functions), timeout=20)

    def go(fn):
        barrier.wait()
        return fn()

    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        return list(pool.map(go, functions))


def wait_for(fn, timeout=12):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = fn()
        if value:
            return value
        time.sleep(.15)
    raise AssertionError(f"Timeout waiting for {fn}")


def pending(order):
    with SessionLocal() as db:
        return db.scalar(select(DeliveryOffer).where(DeliveryOffer.order_id == order.id,
                                                    DeliveryOffer.status == OfferStatus.PENDING))


def assert_consistent():
    with SessionLocal() as db:
        assert not db.execute(text("""
            SELECT r.id FROM riders r WHERE r.active_orders<0 OR r.active_orders +
              (SELECT count(*) FROM delivery_offers f WHERE f.rider_id=r.id AND f.status='PENDING'
               AND expires_at > clock_timestamp()) > r.capacity OR r.active_orders <>
              (SELECT count(*) FROM orders o WHERE o.rider_id=r.id AND o.status IN ('READY','PICKED_UP'))
        """)).all()
        assert not db.execute(text("""
            SELECT o.id FROM orders o LEFT JOIN delivery_offers f ON f.order_id=o.id AND f.status='ACCEPTED'
            WHERE o.rider_id IS DISTINCT FROM f.rider_id OR f.accepted_at>=f.expires_at
        """)).all()
        assert not db.execute(text("""
            SELECT order_id FROM delivery_offers WHERE status IN ('ACCEPTED','PENDING')
            GROUP BY order_id HAVING count(*)>1
        """)).all()
