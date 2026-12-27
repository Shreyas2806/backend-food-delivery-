from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.database import get_db
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.schemas.auth import LoginRequest, LoginResponse, RegisterRequest
from app.schemas.user import UserResponse
from app.services.auth_service import authenticate, register_customer

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    user = register_customer(db, payload.name, payload.email, payload.password)
    return build_user_response(db, user)


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = authenticate(db, payload.email, payload.password)
    return LoginResponse(
        access_token=create_access_token(user.id, user.role.value),
        role=user.role,
        user_id=user.id,
    )


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return build_user_response(db, current_user)


def build_user_response(db: Session, user: User) -> dict:
    rider_id = None
    restaurant_id = None
    if user.role.value == "RIDER":
        rider = db.scalar(select(Rider).where(Rider.user_id == user.id))
        rider_id = rider.id if rider else None
    if user.role.value == "RESTAURANT":
        restaurant = db.scalar(select(Restaurant).where(Restaurant.user_id == user.id))
        restaurant_id = restaurant.id if restaurant else None
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
        "rider_id": rider_id,
        "restaurant_id": restaurant_id,
    }
