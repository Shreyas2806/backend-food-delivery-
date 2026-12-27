from app.core.config import settings
from app.core.redis import get_redis_client
from dispatch_support import dispatch, respond, seed
from tracking_support import auth, events, ping, server, track, until


def test_freshness_and_reconnect(monkeypatch):
    # Shorten only the freshness window. The default 60-second boundary is tested separately.
    monkeypatch.setattr(settings, "eta_max_location_age_seconds", 1)
    case = seed()
    with server() as http:
        offer = dispatch(case.order)
        assert respond(http, case.rider, offer).is_success
        with track(http, case.order) as response:
            stream = events(response)
            assert until(stream, "snapshot")["location"] is None
            ping(http, case.rider, 13.002)
            assert until(stream, "rider_online")["eta_minutes"] is not None
            body = until(stream, "rider_offline")
            assert body["location"] is body["eta_minutes"] is None and body["status"] == "READY"
            ping(http, case.rider, 13.003)
            assert until(stream, "rider_online")["location"]["lat"] == 13.003
        ping(http, case.rider, 13.004)
        with track(http, case.order, {**auth(case.order), "Last-Event-ID": "previous-session"}) as response:
            assert until(events(response), "snapshot")["location"]["lat"] == 13.004


def test_pubsub_socket_recovery():
    case = seed()
    with server() as http:
        ping(http, case.rider, 13.001)
        assert respond(http, case.rider, dispatch(case.order)).is_success
        with track(http, case.order) as response:
            stream = events(response)
            until(stream, "snapshot")
            redis = get_redis_client()
            assert settings.redis_host == "test-redis"
            assert redis.execute_command("CLIENT", "KILL", "TYPE", "pubsub") >= 1
            assert until(stream, "tracking_unavailable")["location"] is None
            assert until(stream, "snapshot")["location"]["lat"] == 13.001
            ping(http, case.rider, 13.002)
            assert until(stream, "location_update")["location"]["lat"] == 13.002
