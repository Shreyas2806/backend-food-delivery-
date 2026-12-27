import json
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import uvicorn

from app.core.security import create_access_token
from app.main import app
from app.models import UserRole
from dispatch_support import headers, wait_for


@contextmanager
def server():
    # A live HTTP server flushes events as they arrive. ASGI test clients can buffer forever.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        instance = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=2))
        thread = threading.Thread(target=instance.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: instance.started, timeout=8)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as http:
                yield http
        finally:
            instance.should_exit = True
            thread.join(timeout=6)
            assert not thread.is_alive()


def auth(order):
    return {"Authorization": "Bearer " + create_access_token(order.customer_id, UserRole.CUSTOMER.value)}


def track(http, order, token=None):
    return http.stream("GET", f"/api/orders/{order.id}/track", headers=auth(order) if token is None else token)


def ping(http, rider, lat):
    response = http.post(f"/api/riders/{rider.id}/location", headers=headers(rider), json={"lat": lat, "lng": 77})
    response.raise_for_status()
    return response.json()


def events(response):
    response.raise_for_status()
    name = None
    for line in response.iter_lines():
        if line.startswith("event: "):
            name = line[7:]
        elif line.startswith("data: "):
            yield name, json.loads(line[6:])
        elif line.startswith(": heartbeat"):
            yield "heartbeat", {}


def until(stream, event, timeout=6):
    end = time.monotonic() + timeout
    for name, data in stream:
        if name == event:
            return data
        assert time.monotonic() < end, f"Timeout waiting for {event}"
    raise AssertionError(f"Closed before {event}")
