import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.core.redis import get_redis_client, rider_location_key, riders_geo_key
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.main import app
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.geo_service import find_nearest_available_riders
from app.workers.location_cleanup import cleanup_stale_locations


def test_100_riders_updating_simultaneously(client: TestClient):
    eval_resp = client.post(
        "/api/eval/actors",
        json={
            "riders": 100,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    assert eval_resp.status_code == 200
    riders = eval_resp.json()["riders"]

    barrier = threading.Barrier(len(riders))

    def send_update(idx: int) -> int:
        rider = riders[idx]
        lat = 12.9716 + (idx * 0.0001)
        lng = 77.5946 + (idx * 0.0001)
        local_client = TestClient(app)
        barrier.wait(timeout=15)
        resp = local_client.post(
            f"/api/riders/{rider['id']}/location",
            headers={"Authorization": f"Bearer {rider['token']}"},
            json={"lat": lat, "lng": lng},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=100) as pool:
        statuses = list(pool.map(send_update, range(len(riders))))

    assert all(s == 200 for s in statuses), f"Unexpected statuses: {set(statuses)}"

    r = get_redis_client()
    for rider in riders:
        meta = r.hgetall(rider_location_key(rider["id"]))
        assert meta["rider_id"] == rider["id"]
        assert r.zscore(riders_geo_key(), rider["id"]) is not None


def test_concurrent_same_rider_updates_search_and_cleanup(client: TestClient):
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        user = User(name="ConcR", email=f"lconc-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add(user)
        db.flush()
        rider = Rider(user_id=user.id, capacity=2, is_available=True)
        db.add(rider)
        db.commit()
        rider_id = rider.id
        token = create_access_token(user.id, UserRole.RIDER.value)
    finally:
        db.close()

    workers = 20
    barrier = threading.Barrier(workers)

    def task(idx: int) -> int:
        if idx % 4 == 0:
            local_db = SessionLocal()
            try:
                barrier.wait(timeout=10)
                find_nearest_available_riders(local_db, get_redis_client(), 12.9716, 77.5946)
                return 200
            finally:
                local_db.close()
        elif idx % 4 == 1:
            barrier.wait(timeout=10)
            cleanup_stale_locations(get_redis_client(), ttl_seconds=60)
            return 200
        else:
            barrier.wait(timeout=10)
            resp = client.post(
                f"/api/riders/{rider_id}/location",
                headers={"Authorization": f"Bearer {token}"},
                json={"lat": 12.9716 + idx * 0.0001, "lng": 77.5946 + idx * 0.0001},
            )
            return resp.status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        statuses = list(pool.map(task, range(workers)))

    assert all(s == 200 for s in statuses)
    r = get_redis_client()
    meta = r.hgetall(rider_location_key(rider_id))
    pos = r.geopos(riders_geo_key(), str(rider_id))[0]
    assert abs(float(meta["lat"]) - pos[1]) < 0.0001
    assert abs(float(meta["lng"]) - pos[0]) < 0.0001
