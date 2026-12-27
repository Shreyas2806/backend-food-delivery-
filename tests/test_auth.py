import jwt
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token
from app.database import SessionLocal
from app.models.user import User


def test_register_login_me_and_password_hash(client: TestClient):
    response = client.post("/api/auth/register", json={
        "name": "Test Customer",
        "email": "Test.Customer@example.com",
        "password": "StrongPassword123",
    })
    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "CUSTOMER"
    assert "password_hash" not in body

    login = client.post("/api/auth/login", json={
        "email": "test.customer@example.com",
        "password": "StrongPassword123",
    })
    assert login.status_code == 200
    token = login.json()["access_token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200

    db = SessionLocal()
    try:
        user = db.query(User).filter_by(email="test.customer@example.com").one()
        assert user.password_hash and user.password_hash != "StrongPassword123"
    finally:
        db.close()


def test_duplicate_and_validation(client: TestClient):
    payload = {"name": "One", "email": "duplicate@example.com", "password": "StrongPassword123"}
    assert client.post("/api/auth/register", json=payload).status_code == 201
    assert client.post("/api/auth/register", json=payload).status_code == 409
    assert client.post("/api/auth/register", json={"name": "Bad", "email": "bad", "password": "StrongPassword123"}).status_code == 422
    assert client.post("/api/auth/register", json={"name": "Weak", "email": "weak@example.com", "password": "short"}).status_code == 422


def test_login_failures_and_jwt(client: TestClient):
    client.post("/api/auth/register", json={"name": "Login", "email": "login@example.com", "password": "StrongPassword123"})
    assert client.post("/api/auth/login", json={"email": "login@example.com", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "missing@example.com", "password": "StrongPassword123"}).status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_expired_and_invalid_jwt(client: TestClient):
    expired = jwt.encode(
        {"sub": "00000000-0000-0000-0000-000000000000", "role": "CUSTOMER", "iat": 1, "exp": 2},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer invalid"}).status_code == 401
