from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.dependencies import require_roles
from app.core.exceptions import RestaurantNotFoundError, RiderNotFoundError
from app.database import get_db
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.schemas.rider import RiderResponse
from app.schemas.restaurant import RestaurantResponse
from app.schemas.user import UserResponse

router = APIRouter(tags=["Riders", "Restaurants", "Admin"])


@router.get("/api/riders/me", response_model=RiderResponse)
def rider_me(
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
):
    rider = db.scalar(select(Rider).where(Rider.user_id == current_user.id))
    if rider is None:
        raise RiderNotFoundError()
    return rider


@router.get("/api/restaurants/me", response_model=RestaurantResponse)
def restaurant_me(
    current_user: User = Depends(require_roles(UserRole.RESTAURANT)),
    db: Session = Depends(get_db),
):
    restaurant = db.scalar(select(Restaurant).where(Restaurant.user_id == current_user.id))
    if restaurant is None:
        raise RestaurantNotFoundError()
    return restaurant


@router.get("/api/admin/users", response_model=list[UserResponse])
def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    users = db.scalars(
        select(User)
        .options(selectinload(User.rider), selectinload(User.restaurant))
        .order_by(User.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return [
        {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "is_active": user.is_active,
            "rider_id": user.rider.id if user.rider else None,
            "restaurant_id": user.restaurant.id if user.restaurant else None,
        }
        for user in users
    ]
