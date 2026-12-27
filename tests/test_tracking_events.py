from datetime import datetime, timedelta, timezone
from uuid import uuid4

from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import IntegrityError

from app.core.redis import get_redis_client, rider_location_channel
from app.database import SessionLocal
from app.models import Order, OrderStatus
from app.realtime.connection_manager import Client, TrackingHub
from app.schemas.tracking import LocationSample
from dispatch_support import deliver, seed
from tracking_support import events, server, track, until


def test_malformed_unrelated_and_stale_updates():
    hub = TrackingHub()
    client = Client(uuid4())
    rider_id = uuid4()
    hub.switch_rider(client, rider_id)
    channel = rider_location_channel(rider_id)
    current = LocationSample(event="rider.location.updated", rider_id=rider_id, lat=13, lng=77,
                             timestamp=datetime.now(timezone.utc))
    for value in (b"{}", b"invalid", b"0"*20000,
                  current.model_copy(update={"rider_id": uuid4()}).model_dump_json().encode()):
        hub._route(channel, value)
    assert client.latest is None
    hub._route(channel, current.model_dump_json().encode())
    stale = current.model_copy(update={"timestamp": current.timestamp - timedelta(seconds=10)})
    hub._route(channel, stale.model_dump_json().encode())
    assert client.latest.timestamp == current.timestamp
    hub.switch_rider(client, uuid4())
    hub._route(channel, current.model_dump_json().encode())
    assert client.latest is None and channel not in hub.listeners


def test_publish_outage_keeps_commit_and_reconciles(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "tracking_reconcile_interval_seconds", .25)
    case = seed(status=OrderStatus.PLACED)

    def outage(*_):
        raise RedisConnectionError("offline")

    with server() as http, track(http, case.order) as response:
        stream = events(response)
        until(stream, "snapshot")
        monkeypatch.setattr(get_redis_client(), "publish", outage)
        assert deliver(http, case.owner, case.order, "ACCEPTED").is_success
        assert until(stream, "order_status")["status"] == "ACCEPTED"
        with SessionLocal() as db:
            assert db.get(Order, case.order.id).status == OrderStatus.ACCEPTED


def test_rollback_never_publishes(monkeypatch, client):
    from app.services import order_service
    case = seed(status=OrderStatus.ACCEPTED)
    sent = []
    monkeypatch.setattr(order_service, "publish_order_status_event", sent.append)

    def rollback(*args, **kwargs):
        raise IntegrityError("test rollback", {}, None)

    monkeypatch.setattr(order_service, "enqueue_dispatch_outbox_event", rollback)
    assert deliver(client, case.owner, case.order, "READY").status_code == 503
    with SessionLocal() as db:
        assert db.get(Order, case.order.id).status == OrderStatus.ACCEPTED
    assert sent == []
