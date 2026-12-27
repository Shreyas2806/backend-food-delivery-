import logging
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    InvalidOrderItemsError,
    MenuItemNotFoundError,
    MenuItemUnavailableError,
    OrderAccessDeniedError,
    OrderNotFoundError,
    RestaurantNotFoundError,
    RestaurantUnavailableError,
)
from app.core.order_state_machine import (
    apply_status_timestamp,
    validate_order_ownership,
    validate_payment_requirement,
    validate_transition,
    validate_transition_permission,
)
from app.models.menu_item import MenuItem
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.order_status_history import OrderStatusHistory
from app.models.payment import Payment
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.schemas.order import CreateOrderRequest, OrderStatusUpdateRequest
from app.services.idempotency_service import (
    aggregate_order_items,
    compute_order_request_hash,
    get_existing_idempotent_order,
    normalize_idempotency_key,
)
from app.realtime.event_publisher import publish_order_status_event
from app.services.outbox_service import enqueue_dispatch_outbox_event


logger = logging.getLogger("tomato.orders")


def _is_idempotency_conflict(exc: IntegrityError) -> bool:
    orig = exc.orig
    pgcode = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None) if diag else None
    if constraint_name == "uq_orders_customer_idempotency_key":
        return True
    return pgcode == "23505" and "uq_orders_customer_idempotency_key" in str(orig)


def _resolve_actor_profile_ids(db: Session, user: User) -> tuple[UUID | None, UUID | None]:
    restaurant_id = None
    rider_id = None
    if user.role == UserRole.RESTAURANT:
        restaurant_id = db.scalar(select(Restaurant.id).where(Restaurant.user_id == user.id))
    elif user.role == UserRole.RIDER:
        rider_id = db.scalar(select(Rider.id).where(Rider.user_id == user.id))
    return restaurant_id, rider_id


def create_order(
    db: Session,
    current_user: User,
    payload: CreateOrderRequest,
    raw_idempotency_key: str | None,
) -> tuple[Order, bool]:
    idempotency_key = normalize_idempotency_key(raw_idempotency_key)
    request_hash = compute_order_request_hash(payload)

    existing = get_existing_idempotent_order(db, current_user.id, idempotency_key, request_hash)
    if existing is not None:
        return existing, False

    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == payload.restaurant_id))
    if restaurant is None:
        raise RestaurantNotFoundError()
    if not restaurant.is_active:
        raise RestaurantUnavailableError()

    item_quantities = aggregate_order_items(payload.items)
    if not item_quantities:
        raise InvalidOrderItemsError("Order must contain at least one item")

    menu_items = db.scalars(select(MenuItem).where(MenuItem.id.in_(list(item_quantities.keys())))).all()
    menu_by_id = {item.id: item for item in menu_items}

    ordered_items: list[OrderItem] = []
    total = Decimal("0.00")

    for menu_item_id, quantity in item_quantities.items():
        menu_item = menu_by_id.get(menu_item_id)
        if menu_item is None:
            raise MenuItemNotFoundError()
        if menu_item.restaurant_id != restaurant.id:
            raise InvalidOrderItemsError("All order items must belong to the same restaurant")
        if not menu_item.is_available:
            raise MenuItemUnavailableError(menu_item.name)

        unit_price = Decimal(menu_item.price).quantize(Decimal("0.01"))
        subtotal = (unit_price * quantity).quantize(Decimal("0.01"))
        total += subtotal
        ordered_items.append(
            OrderItem(
                menu_item_id=menu_item.id,
                item_name=menu_item.name,
                quantity=quantity,
                unit_price=unit_price,
                subtotal=subtotal,
            )
        )

    now = datetime.now(timezone.utc)
    order = Order(
        customer_id=current_user.id,
        restaurant_id=restaurant.id,
        rider_id=None,
        status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        total=total.quantize(Decimal("0.01")),
        delivery_latitude=payload.delivery_location.lat,
        delivery_longitude=payload.delivery_location.lng,
        delivery_address=payload.delivery_address.strip() if payload.delivery_address else None,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        created_at=now,
        updated_at=now,
    )

    try:
        db.add(order)
        db.flush()
        for order_item in ordered_items:
            order_item.order_id = order.id
            order_item.created_at = now
        db.add_all(ordered_items)
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                previous_status=None,
                new_status=OrderStatus.PLACED,
                changed_by=current_user.id,
                reason=None,
                changed_at=now,
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _is_idempotency_conflict(exc):
            winning_order = get_existing_idempotent_order(db, current_user.id, idempotency_key, request_hash)
            if winning_order is not None:
                return winning_order, False
        raise
    except Exception:
        db.rollback()
        raise

    created_order = db.scalar(
        select(Order).options(selectinload(Order.items)).where(Order.id == order.id)
    )
    assert created_order is not None
    return created_order, True


def get_order_by_id(db: Session, order_id: UUID, current_user: User) -> Order:
    order = db.scalar(
        select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
    )
    if order is None:
        raise OrderNotFoundError()
    restaurant_id, rider_id = _resolve_actor_profile_ids(db, current_user)
    validate_order_ownership(current_user, order, restaurant_id=restaurant_id, rider_id=rider_id)
    return order


def list_customer_orders(
    db: Session,
    current_user: User,
    status_filter: OrderStatus | None,
    page: int,
    page_size: int,
) -> list[Order]:
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.customer_id == current_user.id)
    )
    if status_filter is not None:
        stmt = stmt.where(Order.status == status_filter)
    stmt = stmt.order_by(Order.created_at.desc(), Order.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return list(db.scalars(stmt).all())


def list_restaurant_orders(
    db: Session,
    restaurant_id: UUID,
    current_user: User,
    status_filter: OrderStatus | None,
    page: int,
    page_size: int,
) -> list[Order]:
    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise RestaurantNotFoundError()
    if current_user.role != UserRole.ADMIN and restaurant.user_id != current_user.id:
        raise OrderAccessDeniedError("You do not have permission to view this restaurant's orders")

    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.restaurant_id == restaurant_id)
    )
    if status_filter is not None:
        stmt = stmt.where(Order.status == status_filter)
    stmt = stmt.order_by(Order.created_at.desc(), Order.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return list(db.scalars(stmt).all())


def update_order_status(
    db: Session,
    order_id: UUID,
    current_user: User,
    payload: OrderStatusUpdateRequest,
) -> Order:
    restaurant_id, rider_id = _resolve_actor_profile_ids(db, current_user)

    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise OrderNotFoundError()

    clean_reason = payload.reason.strip() if payload.reason and payload.reason.strip() else None

    validate_transition_permission(
        current_user,
        order,
        payload.status,
        restaurant_id=restaurant_id,
        rider_id=rider_id,
        reason=clean_reason,
    )

    if order.status == payload.status:
        return order

    validate_transition(order.status, payload.status)
    validate_payment_requirement(order, payload.status)

    previous_status = order.status
    now = datetime.now(timezone.utc)
    order.status = payload.status
    order.updated_at = now
    apply_status_timestamp(order, payload.status, now)
    if payload.status == OrderStatus.CANCELLED and clean_reason is not None:
        order.cancellation_reason = clean_reason
    if payload.status == OrderStatus.CANCELLED and order.payment_status == PaymentStatus.SUCCEEDED:
        paid_payment = db.scalar(
            select(Payment).where(Payment.order_id == order.id, Payment.status == PaymentStatus.SUCCEEDED)
        )
        if paid_payment is not None:
            paid_payment.needs_reconciliation = True
            paid_payment.updated_at = now

    try:
        if payload.status == OrderStatus.READY:
            enqueue_dispatch_outbox_event(
                db,
                order_id=order.id,
                event_type="ORDER_READY",
                deduplication_key=f"ORDER_READY:{order.id}",
            )
        if payload.status == OrderStatus.DELIVERED and order.rider_id is not None:
            _ = db.scalar(select(Rider).where(Rider.id == order.rider_id).with_for_update())
            db.execute(
                text(
                    "UPDATE riders SET active_orders = active_orders - 1, updated_at = :now "
                    "WHERE id = :rider_id AND active_orders > 0"
                ),
                {"now": now, "rider_id": order.rider_id},
            )
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                previous_status=previous_status,
                new_status=payload.status,
                changed_by=current_user.id,
                reason=clean_reason,
                changed_at=now,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    publish_order_status_event(order)
    if payload.status == OrderStatus.READY:
        logger.info("ORDER_READY order_id=%s", order.id)
    elif payload.status == OrderStatus.DELIVERED and order.rider_id:
        logger.info("RIDER_CAPACITY_RELEASED order_id=%s rider_id=%s", order.id, order.rider_id)
    db.refresh(order)
    return order


def get_order_history(db: Session, order_id: UUID, current_user: User) -> tuple[UUID, list[OrderStatusHistory]]:
    order = db.scalar(select(Order).where(Order.id == order_id))
    if order is None:
        raise OrderNotFoundError()
    restaurant_id, rider_id = _resolve_actor_profile_ids(db, current_user)
    validate_order_ownership(current_user, order, restaurant_id=restaurant_id, rider_id=rider_id)

    history = list(
        db.scalars(
            select(OrderStatusHistory)
            .where(OrderStatusHistory.order_id == order.id)
            .order_by(OrderStatusHistory.changed_at.asc(), OrderStatusHistory.id.asc())
        ).all()
    )
    return order.id, history
