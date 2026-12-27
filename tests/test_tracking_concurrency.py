from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.core.config import settings
from app.core.redis import rider_location_channel
from app.database import SessionLocal, engine
from app.models import Order, User, UserRole
from app.main import app
from app.realtime.connection_manager import Client
from app.schemas.tracking import LocationSample
from dispatch_support import dispatch, respond, seed, wait_for
from tracking_support import events, ping, server, track, until


def test_events_cross_api_processes():
    import socket
    import subprocess
    import sys

    import httpx

    case = seed()
    # The Linux Compose test runner passes a bound loopback socket to an independent API.
    script = """
import socket, sys, uvicorn
listener = socket.socket(fileno=int(sys.argv[1]))
uvicorn.Server(uvicorn.Config('app.main:app', log_level='error')).run(sockets=[listener])
"""
    with server() as first, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        fd = listener.fileno()
        child = subprocess.Popen([sys.executable, "-c", script, str(fd)], pass_fds=(fd,))
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", timeout=4) as second:
                def ready():
                    try:
                        return second.get("/health").is_success
                    except httpx.TransportError:
                        return False

                wait_for(ready)
                with track(second, case.order) as response:
                    stream = events(response)
                    until(stream, "snapshot")
                    assert respond(first, case.rider, dispatch(case.order)).is_success
                    until(stream, "rider_assigned")
                    ping(first, case.rider, 13.007)
                    assert until(stream, "location_update")["location"]["lat"] == 13.007
        finally:
            child.terminate()
            try:
                child.wait(timeout=6)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)


def test_two_devices_share_subscriptions_and_cleanup():
    case = seed(distances=(.001, .005))
    with server() as http:
        ping(http, case.rider, 13.001)
        assert respond(http, case.rider, dispatch(case.order)).is_success
        with track(http, case.order) as one, track(http, case.order) as two:
            a, b = events(one), events(two)
            assert until(a, "snapshot")["order_id"] == until(b, "snapshot")["order_id"]
            hub = app.state.tracking_hub
            assert len(hub.listeners[rider_location_channel(case.rider.id)]) == 2
            assert len(hub.confirmed) == 3
            assert engine.pool.checkedout() == 0
            ping(http, case.riders[1], 13.009)
            ping(http, case.rider, 13.003)
            for stream in (a, b):
                assert until(stream, "location_update")["location"]["lat"] == 13.003
        wait_for(lambda: not hub.listeners and not hub.clients and not hub.confirmed)


def test_two_customers_and_assignment_switch(monkeypatch):
    from app.realtime.event_publisher import publish_rider_assignment_event
    monkeypatch.setattr(settings, "tracking_reconcile_interval_seconds", .3)
    case = seed(count=2, capacity=1, distances=(.001, .003))
    a, b = case.orders
    first, second = case.riders
    with SessionLocal() as db:
        customer = User(name="Independent", email=f"{uuid4()}@example.com", role=UserRole.CUSTOMER)
        db.add(customer)
        db.flush()
        b.customer_id = db.get(Order, b.id).customer_id = customer.id
        db.commit()
    with server() as http, track(http, a) as left, track(http, b) as right:
        streams = events(left), events(right)
        for stream in streams:
            assert until(stream, "snapshot")["rider_id"] is None
        for job, rider in [(a, first), (b, second)]:
            assert respond(http, rider, dispatch(job)).is_success
        for stream, rider in zip(streams, case.riders):
            assert until(stream, "rider_assigned")["rider_id"] == str(rider.id)
        ping(http, first, 13.002)
        ping(http, second, 13.004)
        for stream, order, lat in zip(streams, [a, b], [13.002, 13.004]):
            point = until(stream, "location_update")
            assert point["order_id"] == str(order.id) and point["location"]["lat"] == lat
        # Simulate a corrected assignment in the isolated database.
        with SessionLocal() as db:
            db.get(Order, a.id).rider_id = second.id
            db.commit()
        publish_rider_assignment_event(a.id, second.id, datetime.now(timezone.utc))
        assert until(streams[0], "rider_assigned")["rider_id"] == str(second.id)
        assert rider_location_channel(first.id) not in app.state.tracking_hub.listeners
        ping(http, first, 13.008)
        ping(http, second, 13.006)
        sample = until(streams[0], "location_update")
        if sample["location"]["lat"] == 13.004:
            sample = until(streams[0], "location_update")
        assert sample["location"]["lat"] == 13.006


def test_slow_client_preserves_latest_and_control_signals():
    client = Client(uuid4())
    client.rider_id = uuid4()
    start = datetime.now(timezone.utc)
    for i in range(500):
        client.push(LocationSample(event="rider.location.updated", rider_id=client.rider_id,
                                   lat=12, lng=77, timestamp=start + timedelta(seconds=i)))
        client.push("sync")
    assert len(client.controls) == 1 <= settings.tracking_client_queue_size
    assert client.latest.timestamp == start + timedelta(seconds=499)
    client.push("close")
    assert client.latest is None
