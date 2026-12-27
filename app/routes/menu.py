from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import require_roles
from app.database import get_db
from app.models.user import User, UserRole
from app.schemas.menu import MenuItemCreateRequest, MenuItemResponse, MenuItemUpdateRequest
from app.services.menu_service import create_menu_item, list_restaurant_menu, update_menu_item

router = APIRouter(prefix="/api/restaurants/{restaurant_id}/menu", tags=["Menu"])


@router.post(
    "",
    response_model=MenuItemResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a menu item",
    description="Create a new menu item for a restaurant. Restricted to the owning RESTAURANT account.",
)
def create_item(
    restaurant_id: UUID,
    payload: MenuItemCreateRequest,
    current_user: User = Depends(require_roles(UserRole.RESTAURANT)),
    db: Session = Depends(get_db),
):
    return create_menu_item(db, restaurant_id, current_user, payload)


@router.get(
    "",
    response_model=list[MenuItemResponse],
    summary="Get restaurant menu",
    description="Return paginated available menu items for a restaurant. Returns 404 if the restaurant does not exist.",
)
def get_menu(
    restaurant_id: UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return list_restaurant_menu(db, restaurant_id, page, page_size)


@router.patch(
    "/{item_id}",
    response_model=MenuItemResponse,
    summary="Update a menu item",
    description="Update name, description, price, or availability of a menu item. Restricted to the owning RESTAURANT account. Preserves existing order item snapshots.",
)
def patch_item(
    restaurant_id: UUID,
    item_id: UUID,
    payload: MenuItemUpdateRequest,
    current_user: User = Depends(require_roles(UserRole.RESTAURANT)),
    db: Session = Depends(get_db),
):
    return update_menu_item(db, restaurant_id, item_id, current_user, payload)
