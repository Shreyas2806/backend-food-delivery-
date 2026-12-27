import uuid

from fastapi.testclient import TestClient

from app.core.redis import get_redis_client
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.services.geo_service import find_nearest_available_riders, find_riders_for_restaurant, haversine_km


def _seed_geo_riders():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        admin = User(name="GeoAdmin", email=f"geo-a-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.ADMIN)
        owner = User(name="GeoOwner", email=f"geo-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([admin, owner])
        db.flush()
        rest = Restaurant(user_id=owner.id, name="GeoRest", latitude=12.9716, longitude=77.5946, is_active=True)
        db.add(rest)

        riders = []
        specs = [
            ("r1_near_ok", True, True, 2, 1),       # eligible, 0.4km
            ("r2_full_cap", True, True, 2, 2),      # full capacity
            ("r3_offline", True, True, 2, 0),       # will not send GPS
            ("r4_unavail", True, False, 2, 0),      # operationally unavailable
            ("r5_inactive", False, True, 2, 0),     # inactive user
            ("r6_far_ok", True, True, 2, 0),        # eligible, ~1.1km
            ("r7_outside", True, True, 2, 0),       # outside 5km (~12km)
        ]
        for label, u_active, r_avail, cap, active_ord in specs:
            u = User(name=label, email=f"{label}-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER, is_active=u_active)
            db.add(u)
            db.flush()
            rd = Rider(user_id=u.id, capacity=cap, active_orders=active_ord, is_available=r_avail)
            db.add(rd)
            db.flush()
            riders.append((label, rd.id, create_access_token(u.id, UserRole.RIDER.value)))
        db.commit()
        return admin, rest.id, riders, create_access_token(admin.id, UserRole.ADMIN.value)
    finally:
        db.close()


def test_nearest_available_rider_search_and_filtering(client: TestClient):
    _, rest_id, riders, admin_token = _seed_geo_riders()
    coords = {
        "r1_near_ok": (12.9750, 77.5946),
        "r2_full_cap": (12.9765, 77.5946),
        "r4_unavail": (12.9775, 77.5946),
        "r5_inactive": (12.9785, 77.5946),
        "r6_far_ok": (12.9815, 77.5946),
        "r7_outside": (13.0800, 77.5946),
    }
    id_by_label = {label: rid for label, rid, _ in riders}

    for label, rid, tok in riders:
        if label == "r3_offline":
            continue
        lat, lng = coords[label]
        if label == "r5_inactive":
            # Directly populate Redis GEO/online to ensure PostgreSQL user.is_active filters it out
            from app.core.redis import rider_online_key, riders_geo_key
            r = get_redis_client()
            r.geoadd(riders_geo_key(), (lng, lat, str(rid)))
            r.set(rider_online_key(rid), "1", ex=60)
            continue
        assert client.post(
            f"/api/riders/{rid}/location",
            headers={"Authorization": f"Bearer {tok}"},
            json={"lat": lat, "lng": lng},
        ).status_code == 200

    db = SessionLocal()
    try:
        r = get_redis_client()
        found = find_riders_for_restaurant(db, r, rest_id, radius_km=5.0, limit=10)
        found_ids = [item["rider_id"] for item in found]
        assert found_ids == [id_by_label["r1_near_ok"], id_by_label["r6_far_ok"]]
        assert found[0]["remaining_capacity"] == 1
        assert found[1]["remaining_capacity"] == 2

        # Verify Haversine tolerance
        expected_km = haversine_km(12.9716, 77.5946, 12.9750, 77.5946)
        assert abs(found[0]["distance_km"] - expected_km) < 0.05

        # Exclusion list skips r1
        found_excl = find_nearest_available_riders(
            db, r, 12.9716, 77.5946, radius_km=5.0, limit=1, excluded_rider_ids={id_by_label["r1_near_ok"]}
        )
        assert [item["rider_id"] for item in found_excl] == [id_by_label["r6_far_ok"]]
    finally:
        db.close()

    # Admin nearby endpoint & validation
    ok = client.get(
        "/api/admin/riders/nearby?lat=12.9716&lng=77.5946&radius_km=5&limit=1",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert ok.status_code == 200
    assert ok.json()["count"] == 1
    assert ok.json()["riders"][0]["id"] == str(id_by_label["r1_near_ok"])

    # Invalid radius rejected
    assert client.get(
        "/api/admin/riders/nearby?lat=12.9716&lng=77.5946&radius_km=-1",
        headers={"Authorization": f"Bearer {admin_token}"},
    ).status_code == 400
    assert client.get(
        "/api/admin/riders/nearby?lat=12.9716&lng=77.5946&radius_km=100",
        headers={"Authorization": f"Bearer {admin_token}"},
    ).status_code == 400
