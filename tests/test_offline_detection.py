import time
import uuid

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.redis import get_redis_client, riders_geo_key
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.location_service import get_rider_location, is_rider_online
from app.workers.location_cleanup import cleanup_stale_locations


def _create_rider() -> tuple[uuid.UUID, str]:
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        user = User(name="Off Rider", email=f"off-r-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add(user)
        db.flush()
        rider = Rider(user_id=user.id, capacity=2, is_available=True)
        db.add(rider)
        db.commit()
        return rider.id, create_access_token(user.id, UserRole.RIDER.value)
    finally:
        db.close()


def test_ttl_offline_detection_and_cleanup(client: TestClient, monkeypatch):
    rider_id, token = _create_rider()
    r = get_redis_client()

    # Rider without GPS updates is offline
    assert is_rider_online(r, rider_id) is False
    assert get_rider_location(r, rider_id) is None

    # Use short 1s TTL for fast integration test
    monkeypatch.setattr(settings, "rider_location_ttl_seconds", 1)
    assert client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 12.9716, "lng": 77.5946},
    ).status_code == 200
    assert is_rider_online(r, rider_id) is True

    # Wait for TTL expiry -> rider becomes offline even before cleanup runs
    time.sleep(1.5)
    assert is_rider_online(r, rider_id) is False
    assert get_rider_location(r, rider_id) is None

    # Cleanup removes stale GEO entry when offline
    removed = cleanup_stale_locations(r, ttl_seconds=1, now_timestamp=int(time.time()) + 5)
    assert removed >= 1
    assert r.zscore(riders_geo_key(), str(rider_id)) is None

    # Fresh GPS update restores online status and cleanup preserves fresh rider
    monkeypatch.setattr(settings, "rider_location_ttl_seconds", 60)
    assert client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 12.9716, "lng": 77.5946},
    ).status_code == 200
    assert is_rider_online(r, rider_id) is True
    assert cleanup_stale_locations(r, ttl_seconds=60) == 0
    assert r.zscore(riders_geo_key(), str(rider_id)) is not None
