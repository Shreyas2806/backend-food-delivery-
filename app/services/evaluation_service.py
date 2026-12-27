import math
import uuid
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.menu_item import MenuItem
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole

DEFAULT_EVAL_MENU = (
    ("Chicken Biryani", "Hyderabadi chicken biryani", Decimal("250.00")),
    ("Veg Biryani", "Spiced vegetable biryani", Decimal("180.00")),
    ("Paneer Butter Masala", "Creamy tomato paneer curry", Decimal("220.00")),
    ("Coke", "Chilled soft drink", Decimal("50.00")),
)


def create_evaluation_actors(
    db: Session,
    riders: int,
    restaurants: int,
    customers: int,
    near_lat: float,
    near_lng: float,
    rider_capacity: int,
) -> dict:
    batch_id = uuid.uuid4().hex
    rider_users: list[User] = []
    rider_profiles: list[Rider] = []
    restaurant_users: list[User] = []
    restaurant_profiles: list[Restaurant] = []
    customer_users: list[User] = []

    for index in range(riders):
        user = User(
            name=f"Evaluation Rider {index}",
            email=f"eval-rider-{batch_id}-{index}@example.com",
            password_hash=None,
            role=UserRole.RIDER,
            is_active=True,
        )
        rider_users.append(user)
        rider_profiles.append(Rider(user=user, capacity=rider_capacity, active_orders=0, is_available=True))

    for index in range(restaurants):
        user = User(
            name=f"Evaluation Restaurant {index}",
            email=f"eval-restaurant-{batch_id}-{index}@example.com",
            password_hash=None,
            role=UserRole.RESTAURANT,
            is_active=True,
        )
        angle = 2 * math.pi * index / max(restaurants, 1)
        distance = 0.002 * (1 + (index % 5))
        lat = max(-90.0, min(90.0, near_lat + distance * math.sin(angle)))
        lng = max(-180.0, min(180.0, near_lng + distance * math.cos(angle)))
        restaurant_users.append(user)
        restaurant_profiles.append(
            Restaurant(user=user, name=f"Evaluation Restaurant {index}", latitude=lat, longitude=lng, is_active=True)
        )

    for index in range(customers):
        customer_users.append(
            User(
                name=f"Evaluation Customer {index}",
                email=f"eval-customer-{batch_id}-{index}@example.com",
                password_hash=None,
                role=UserRole.CUSTOMER,
                is_active=True,
            )
        )

    db.add_all(rider_users + restaurant_users + customer_users)
    try:
        db.flush()
        db.add_all(rider_profiles + restaurant_profiles)
        db.flush()
        menu_items = [
            MenuItem(
                restaurant_id=profile.id,
                name=name,
                description=description,
                price=price,
                is_available=True,
            )
            for profile in restaurant_profiles
            for name, description, price in DEFAULT_EVAL_MENU
        ]
        if menu_items:
            db.add_all(menu_items)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "riders": [
            {"id": profile.id, "token": create_access_token(user.id, UserRole.RIDER.value), "capacity": profile.capacity}
            for user, profile in zip(rider_users, rider_profiles)
        ],
        "restaurants": [
            {"id": profile.id, "token": create_access_token(user.id, UserRole.RESTAURANT.value)}
            for user, profile in zip(restaurant_users, restaurant_profiles)
        ],
        "customers": [
            {"id": user.id, "token": create_access_token(user.id, UserRole.CUSTOMER.value)}
            for user in customer_users
        ],
    }
