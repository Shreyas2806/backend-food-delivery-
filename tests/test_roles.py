from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.database import SessionLocal
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.core.security import hash_password


def test_role_access(client: TestClient):
    db = SessionLocal()
    customer = User(name="Customer", email="role.customer@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
    rider = User(name="Rider", email="role.rider@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RIDER)
    restaurant = User(name="Restaurant", email="role.restaurant@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
    admin = User(name="Admin", email="role.admin@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.ADMIN)
    db.add_all([customer, rider, restaurant, admin])
    db.flush()
    db.add_all([
        Rider(user=rider, capacity=2, active_orders=0, is_available=True),
        Restaurant(user=restaurant, name="Role Cafe", latitude=12.9716, longitude=77.5946),
    ])
    db.commit()
    db.close()

    customer_token = create_access_token(customer.id, "CUSTOMER")
    rider_token = create_access_token(rider.id, "RIDER")
    restaurant_token = create_access_token(restaurant.id, "RESTAURANT")
    admin_token = create_access_token(admin.id, "ADMIN")

    assert client.get("/api/riders/me", headers={"Authorization": f"Bearer {customer_token}"}).status_code == 403
    assert client.get("/api/admin/users", headers={"Authorization": f"Bearer {rider_token}"}).status_code == 403
    assert client.get("/api/riders/me", headers={"Authorization": f"Bearer {restaurant_token}"}).status_code == 403
    assert client.get("/api/admin/users", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200
