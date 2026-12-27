import json
import uuid

from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import settings
from app.core.redis import (
    get_redis_client,
    rider_location_channel,
    rider_location_key,
    rider_online_key,
    riders_geo_key,
    riders_last_seen_key,
)
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.rider import Rider
from app.models.user import User, UserRole


def _create_rider() -> tuple[uuid.UUID, str]:
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        user = User(name="Loc Rider", email=f"loc-r-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add(user)
        db.flush()
        rider = Rider(user_id=user.id, capacity=2, active_orders=0, is_available=True)
        db.add(rider)
        db.commit()
        return rider.id, create_access_token(user.id, UserRole.RIDER.value)
    finally:
        db.close()


def test_location_ingestion_redis_geo_ttl_and_pubsub(client: TestClient):
    rider_id, token = _create_rider()
    r = get_redis_client()

    pubsub = r.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(rider_location_channel(rider_id))
    pubsub.get_message(timeout=0.5)  # consume subscription confirmation

    resp1 = client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 12.9716, "lng": 77.5946},
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert body1["rider_id"] == str(rider_id)
    assert body1["is_online"] is True

    # Verify GEO index lon/lat ordering
    pos = r.geopos(riders_geo_key(), str(rider_id))[0]
    assert abs(pos[0] - 77.5946) < 0.0001
    assert abs(pos[1] - 12.9716) < 0.0001

    # Verify TTL and metadata
    ttl = r.ttl(rider_online_key(rider_id))
    assert 0 < ttl <= settings.rider_location_ttl_seconds
    meta = r.hgetall(rider_location_key(rider_id))
    assert float(meta["lat"]) == 12.9716
    assert float(meta["lng"]) == 77.5946
    assert r.zscore(riders_last_seen_key(), str(rider_id)) is not None

    # Verify Pub/Sub event published
    msg = None
    for _ in range(5):
        msg = pubsub.get_message(timeout=1.0)
        if msg is not None:
            break
    assert msg is not None
    event_data = json.loads(msg["data"])
    assert event_data["event"] == "rider.location.updated"
    assert event_data["rider_id"] == str(rider_id)
    pubsub.close()

    # Update location again -> replaces coordinates
    resp2 = client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 12.9800, "lng": 77.6000},
    )
    assert resp2.status_code == 200
    pos2 = r.geopos(riders_geo_key(), str(rider_id))[0]
    assert abs(pos2[0] - 77.6000) < 0.0001
    assert abs(pos2[1] - 12.9800) < 0.0001


def test_redis_unavailable_returns_503_and_preserves_postgres(client: TestClient, monkeypatch):
    rider_id, token = _create_rider()
    r = get_redis_client()

    def failing_eval(*args, **kwargs):
        raise RedisConnectionError("Simulated Redis outage")

    def failing_ping(*args, **kwargs):
        raise RedisConnectionError("Simulated Redis outage")

    monkeypatch.setattr(r, "eval", failing_eval)
    monkeypatch.setattr(r, "ping", failing_ping)

    resp = client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 12.9716, "lng": 77.5946},
    )
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "REDIS_UNAVAILABLE"

    ready_resp = client.get("/ready")
    assert ready_resp.status_code == 503
    assert ready_resp.json()["error"]["code"] == "REDIS_UNAVAILABLE"

    monkeypatch.undo()

    # Recovery works and PostgreSQL rider record is intact
    assert client.get("/ready").status_code == 200
    ok_resp = client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 12.9716, "lng": 77.5946},
    )
    assert ok_resp.status_code == 200
