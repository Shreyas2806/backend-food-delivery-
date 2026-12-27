from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import MenuItemNotFoundError, OrderAccessDeniedError, RestaurantNotFoundError
from app.models.menu_item import MenuItem
from app.models.restaurant import Restaurant
from app.models.user import User
from app.schemas.menu import MenuItemCreateRequest, MenuItemUpdateRequest


def _get_owned_restaurant(db: Session, restaurant_id: UUID, current_user: User) -> Restaurant:
    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise RestaurantNotFoundError()
    if restaurant.user_id != current_user.id:
        raise OrderAccessDeniedError("You do not have permission to manage this restaurant's menu")
    return restaurant


def create_menu_item(
    db: Session,
    restaurant_id: UUID,
    current_user: User,
    payload: MenuItemCreateRequest,
) -> MenuItem:
    _get_owned_restaurant(db, restaurant_id, current_user)
    item = MenuItem(
        restaurant_id=restaurant_id,
        name=payload.name,
        description=payload.description.strip() if payload.description is not None else None,
        price=payload.price,
        is_available=payload.is_available,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def list_restaurant_menu(
    db: Session,
    restaurant_id: UUID,
    page: int,
    page_size: int,
) -> list[MenuItem]:
    restaurant_exists = db.scalar(select(Restaurant.id).where(Restaurant.id == restaurant_id))
    if restaurant_exists is None:
        raise RestaurantNotFoundError()
    return list(
        db.scalars(
            select(MenuItem)
            .where(MenuItem.restaurant_id == restaurant_id, MenuItem.is_available.is_(True))
            .order_by(MenuItem.created_at.asc(), MenuItem.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )


def update_menu_item(
    db: Session,
    restaurant_id: UUID,
    item_id: UUID,
    current_user: User,
    payload: MenuItemUpdateRequest,
) -> MenuItem:
    _get_owned_restaurant(db, restaurant_id, current_user)
    item = db.scalar(
        select(MenuItem).where(MenuItem.id == item_id, MenuItem.restaurant_id == restaurant_id)
    )
    if item is None:
        raise MenuItemNotFoundError()

    fields = payload.model_fields_set
    if "name" in fields and payload.name is not None:
        item.name = payload.name
    if "description" in fields:
        item.description = payload.description.strip() if payload.description is not None else None
    if "price" in fields and payload.price is not None:
        item.price = payload.price
    if "is_available" in fields and payload.is_available is not None:
        item.is_available = payload.is_available

    db.commit()
    db.refresh(item)
    return item
