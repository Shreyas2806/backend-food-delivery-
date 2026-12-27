import uuid

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.rider import Rider
from app.models.user import User, UserRole


def test_rider_availability_toggle_and_eligibility(client: TestClient):
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        u1 = User(name="AvR1", email=f"av-r1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        u2 = User(name="AvR2", email=f"av-r2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        db.add_all([u1, u2])
        db.flush()
        r1 = Rider(user_id=u1.id, capacity=3, active_orders=1, is_available=True)
        db.add(r1)
        db.commit()
        r1_id = r1.id
        t1 = create_access_token(u1.id, UserRole.RIDER.value)
        t2 = create_access_token(u2.id, UserRole.RIDER.value)
    finally:
        db.close()

    # Offline initially
    av0 = client.get(f"/api/riders/{r1_id}/availability", headers={"Authorization": f"Bearer {t1}"})
    assert av0.status_code == 200
    assert av0.json()["is_online"] is False
    assert av0.json()["eligible_for_dispatch"] is False
    assert av0.json()["remaining_capacity"] == 2

    # Send GPS -> online & eligible
    assert client.post(
        f"/api/riders/{r1_id}/location",
        headers={"Authorization": f"Bearer {t1}"},
        json={"lat": 12.9716, "lng": 77.5946},
    ).status_code == 200

    av1 = client.get(f"/api/riders/{r1_id}/availability", headers={"Authorization": f"Bearer {t1}"})
    assert av1.json()["is_online"] is True
    assert av1.json()["eligible_for_dispatch"] is True

    # Toggle is_available = False -> stays online, becomes ineligible
    patch_resp = client.patch(
        f"/api/riders/{r1_id}/availability",
        headers={"Authorization": f"Bearer {t1}"},
        json={"is_available": False},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_online"] is True
    assert patch_resp.json()["is_available"] is False
    assert patch_resp.json()["eligible_for_dispatch"] is False

    # Other rider cannot toggle availability
    assert client.patch(
        f"/api/riders/{r1_id}/availability",
        headers={"Authorization": f"Bearer {t2}"},
        json={"is_available": True},
    ).status_code == 403
