import uuid

import jwt
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.rider import Rider
from app.models.user import User, UserRole


def _seed_security():
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        r1_user = User(name="R1", email=f"lsec-r1-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        r2_user = User(name="R2", email=f"lsec-r2-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
        inactive_user = User(name="RI", email=f"lsec-ri-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER, is_active=False)
        cust = User(name="C", email=f"lsec-c-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="O", email=f"lsec-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        admin = User(name="A", email=f"lsec-a-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.ADMIN)
        db.add_all([r1_user, r2_user, inactive_user, cust, owner, admin])
        db.flush()

        r1 = Rider(user_id=r1_user.id, capacity=2)
        r2 = Rider(user_id=r2_user.id, capacity=2)
        ri = Rider(user_id=inactive_user.id, capacity=2)
        db.add_all([r1, r2, ri])
        db.commit()

        return {
            "r1_id": r1.id,
            "r2_id": r2.id,
            "ri_id": ri.id,
            "r1_token": create_access_token(r1_user.id, UserRole.RIDER.value),
            "r2_token": create_access_token(r2_user.id, UserRole.RIDER.value),
            "ri_token": create_access_token(inactive_user.id, UserRole.RIDER.value),
            "cust_token": create_access_token(cust.id, UserRole.CUSTOMER.value),
            "owner_token": create_access_token(owner.id, UserRole.RESTAURANT.value),
            "admin_token": create_access_token(admin.id, UserRole.ADMIN.value),
        }
    finally:
        db.close()


def test_location_authorization_rules(client: TestClient):
    fx = _seed_security()
    coords = {"lat": 12.9716, "lng": 77.5946}

    # Missing, invalid, expired JWT
    assert client.post(f"/api/riders/{fx['r1_id']}/location", json=coords).status_code == 401
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": "Bearer invalid"}, json=coords).status_code == 401
    expired = jwt.encode({"sub": str(uuid.uuid4()), "role": "RIDER", "iat": 1, "exp": 2}, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {expired}"}, json=coords).status_code == 401

    # Customer, Restaurant, Other Rider, Admin cannot update rider location
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['cust_token']}"}, json=coords).status_code == 403
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['owner_token']}"}, json=coords).status_code == 403
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['r2_token']}"}, json=coords).status_code == 403
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['admin_token']}"}, json=coords).status_code == 403

    # Inactive rider rejected
    assert client.post(f"/api/riders/{fx['ri_id']}/location", headers={"Authorization": f"Bearer {fx['ri_token']}"}, json=coords).status_code == 401

    # Missing rider profile -> 404
    assert client.post(f"/api/riders/{uuid.uuid4()}/location", headers={"Authorization": f"Bearer {fx['r1_token']}"}, json=coords).status_code == 404

    # R1 updates own location, Admin can read it, Customer cannot
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['r1_token']}"}, json=coords).status_code == 200
    assert client.get(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['admin_token']}"}).status_code == 200
    assert client.get(f"/api/riders/{fx['r1_id']}/location", headers={"Authorization": f"Bearer {fx['cust_token']}"}).status_code == 403


def test_location_input_validation(client: TestClient):
    fx = _seed_security()
    headers = {"Authorization": f"Bearer {fx['r1_token']}"}

    # Invalid lat/lng, missing fields, boolean, Redis GEO max lat (>85.05112878), NaN/Inf
    for bad in (
        {"lat": 91.0, "lng": 77.5946},
        {"lat": 86.0, "lng": 77.5946},
        {"lat": -86.0, "lng": 77.5946},
        {"lat": 12.9716, "lng": 181.0},
        {"lat": 12.9716},
        {"lng": 77.5946},
        {"lat": True, "lng": 77.5946},
        {"lat": 12.9716, "lng": False},
    ):
        assert client.post(f"/api/riders/{fx['r1_id']}/location", headers=headers, json=bad).status_code == 422

    # NaN / Infinity raw JSON rejected
    assert client.post(
        f"/api/riders/{fx['r1_id']}/location",
        headers={**headers, "Content-Type": "application/json"},
        content=b'{"lat": NaN, "lng": 77.5946}',
    ).status_code == 422

    # Invalid rider UUID
    assert client.post("/api/riders/not-a-uuid/location", headers=headers, json={"lat": 12.9716, "lng": 77.5946}).status_code == 422

    # Valid zero coordinates accepted
    assert client.post(f"/api/riders/{fx['r1_id']}/location", headers=headers, json={"lat": 0.0, "lng": 0.0}).status_code == 200
