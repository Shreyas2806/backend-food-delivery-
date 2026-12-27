import time

from app.core.config import settings
from app.main import app
from app.models import OrderStatus
from dispatch_support import deliver, dispatch, respond, seed, wait_for
from tracking_support import auth, events, ping, server, track, until


def test_live_flow():
    case = seed(status=OrderStatus.PLACED)
    with server() as http:
        schema = http.get("/openapi.json").json()
        operation = schema["paths"]["/api/orders/{order_id}/track"]["get"]
        assert "text/event-stream" in operation["responses"]["200"]["content"]
        assert operation["security"]
        with track(http, case.order) as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["x-accel-buffering"] == "no"
            assert response.headers["cache-control"] == "no-cache, no-transform"
            stream = events(response)
            first = until(stream, "snapshot")
            assert first["status"] == "PLACED" and first["location"] is None
            for status in ("ACCEPTED", "READY"):
                assert deliver(http, case.owner, case.order, status).is_success
                body = until(stream, "order_status")
                assert body["status"] == status and body["eta_minutes"] is None
            assert body["tracking_stage"] == "SEARCHING_FOR_RIDER"
            ping(http, case.rider, 13.002)
            offer = dispatch(case.order)
            assert respond(http, case.rider, offer).is_success
            assigned = until(stream, "rider_assigned")
            assert assigned["rider_id"] == str(case.rider.id) and assigned["eta_minutes"] >= 2
            assert deliver(http, case.rider, case.order, "PICKED_UP").is_success
            assert until(stream, "order_status")["status"] == "PICKED_UP"
            started = time.perf_counter()
            ping(http, case.rider, 13.001)
            point = until(stream, "location_update")
            print(f"Local GPS POST start to SSE receipt {(time.perf_counter() - started) * 1000:.1f} ms")
            assert point["location"] == {"lat": 13.001, "lng": 77}
            assert point["distance_km"] < assigned["distance_km"]
            assert until(stream, "eta_update")["eta_minutes"] == point["eta_minutes"]
            assert deliver(http, case.rider, case.order, "DELIVERED").is_success
            final = until(stream, "delivered")
            assert final["eta_minutes"] == final["distance_km"] == 0 and final["location"] is None
            assert next(stream, None) is None
        ping(http, case.rider, 14)
        with track(http, case.order) as response:
            rows = list(events(response))
            assert len(rows) == 1 and rows[0][0] == "snapshot"
            assert rows[0][1]["location"] is None and rows[0][1]["status"] == "DELIVERED"
        wait_for(lambda: not app.state.tracking_hub.listeners)


def test_heartbeat_cancel_and_disconnect(monkeypatch):
    monkeypatch.setattr(settings, "tracking_heartbeat_seconds", .2)
    case = seed(status=OrderStatus.PLACED)
    with server() as http:
        with track(http, case.order) as response:
            stream = events(response)
            assert until(stream, "heartbeat") == {}
        wait_for(lambda: not app.state.tracking_hub.clients)
        with track(http, case.order) as response:
            stream = events(response)
            until(stream, "snapshot")
            reply = http.post(f"/api/orders/{case.order.id}/status", headers=auth(case.order),
                              json={"status": "CANCELLED"})
            assert reply.is_success
            body = until(stream, "cancelled")
            assert body["eta_minutes"] is None and body["location"] is None
            assert next(stream, None) is None
