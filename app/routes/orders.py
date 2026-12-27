from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, require_roles
from app.database import get_db
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.schemas.order import (
    CreateOrderRequest,
    OrderResponse,
    OrderStatusHistoryResponse,
    OrderStatusUpdateRequest,
    OrderStatusUpdateResponse,
)
from app.services.order_service import (
    create_order,
    get_order_by_id,
    get_order_history,
    list_customer_orders,
    list_restaurant_orders,
    update_order_status,
)

router = APIRouter(tags=["Orders"])


def _serialize_order(order: Order) -> dict:
    return {
        "id": order.id,
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "rider_id": order.rider_id,
        "status": order.status,
        "payment_status": order.payment_status,
        "total": order.total,
        "delivery_location": {
            "lat": order.delivery_latitude,
            "lng": order.delivery_longitude,
        },
        "delivery_address": order.delivery_address,
        "cancellation_reason": order.cancellation_reason,
        "items": order.items,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "accepted_at": order.accepted_at,
        "ready_at": order.ready_at,
        "picked_up_at": order.picked_up_at,
        "delivered_at": order.delivered_at,
        "cancelled_at": order.cancelled_at,
    }


@router.post(
    "/api/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "Existing idempotent order returned"},
        201: {"description": "New order created"},
        400: {"description": "Missing Idempotency-Key or invalid order items"},
        403: {"description": "Only CUSTOMER accounts can create orders"},
        404: {"description": "Restaurant or menu item not found"},
        409: {"description": "Idempotency key reused with different payload, or unavailable restaurant/item"},
    },
    summary="Create an order (idempotent)",
    description=(
        "Create a new order for a CUSTOMER account. Requires an `Idempotency-Key` header. "
        "Returns HTTP 201 for a newly created order and HTTP 200 when returning an existing idempotent order. "
        "Totals are calculated server-side using Decimal arithmetic."
    ),
)
def post_order(
    payload: CreateOrderRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Unique idempotency key per customer order request",
    ),
    current_user: User = Depends(require_roles(UserRole.CUSTOMER)),
    db: Session = Depends(get_db),
):
    order, created = create_order(db, current_user, payload, idempotency_key)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return _serialize_order(order)


@router.get(
    "/api/orders",
    response_model=list[OrderResponse],
    summary="List customer orders",
    description="Return paginated order history for the authenticated CUSTOMER, newest first.",
)
def get_my_orders(
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_roles(UserRole.CUSTOMER)),
    db: Session = Depends(get_db),
):
    orders = list_customer_orders(db, current_user, status_filter, page, page_size)
    return [_serialize_order(order) for order in orders]


@router.get(
    "/api/restaurants/{restaurant_id}/orders",
    response_model=list[OrderResponse],
    summary="List restaurant orders",
    description="Return paginated orders for a restaurant. Accessible to the owning RESTAURANT or ADMIN.",
)
def get_restaurant_orders(
    restaurant_id: UUID,
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_roles(UserRole.RESTAURANT, UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    orders = list_restaurant_orders(db, restaurant_id, current_user, status_filter, page, page_size)
    return [_serialize_order(order) for order in orders]


@router.get(
    "/api/orders/{order_id}",
    response_model=OrderResponse,
    summary="Get order details",
    description="Retrieve order details. Customers see their own orders, restaurants see their orders, riders see assigned orders, admins see all.",
)
def get_order(
    order_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = get_order_by_id(db, order_id, current_user)
    return _serialize_order(order)


@router.post(
    "/api/orders/{order_id}/status",
    response_model=OrderStatusUpdateResponse,
    tags=["Order Status", "Dispatch"],
    summary="Transition or cancel order status",
    description=(
        "Transition order status according to the centralized state machine: "
        "`PLACED -> ACCEPTED` (restaurant, requires payment SUCCEEDED), "
        "`ACCEPTED -> READY` (restaurant) queues asynchronous dispatch. Offers expire after 30 seconds. "
        "Late acceptance returns 409. Retrying a successful acceptance is safe. Assignment leaves the order READY. "
        "Delivery releases rider capacity exactly once. "
        "`READY -> PICKED_UP` (assigned rider), "
        "`PICKED_UP -> DELIVERED` (assigned rider), "
        "and `PLACED/ACCEPTED -> CANCELLED` (customer for PLACED; restaurant/admin for PLACED or ACCEPTED with non-empty reason)."
    ),
)
def post_order_status(
    order_id: UUID,
    payload: OrderStatusUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return update_order_status(db, order_id, current_user, payload)


@router.get(
    "/api/orders/{order_id}/history",
    response_model=OrderStatusHistoryResponse,
    tags=["Order History"],
    summary="Get order status history",
    description="Return chronological status transitions for an order. Enforces the same ownership rules as order retrieval.",
)
def get_history(
    order_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    resolved_order_id, history = get_order_history(db, order_id, current_user)
    return {"order_id": resolved_order_id, "history": history}
