import hashlib
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import AppError, IdempotencyKeyRequiredError, IdempotencyKeyReusedError
from app.models.order import Order
from app.schemas.order import CreateOrderRequest, OrderItemRequest


def normalize_idempotency_key(raw_key: str | None) -> str:
    if raw_key is None:
        raise IdempotencyKeyRequiredError()
    cleaned = raw_key.strip()
    if not cleaned:
        raise IdempotencyKeyRequiredError()
    if len(cleaned) > 255:
        raise AppError("INVALID_IDEMPOTENCY_KEY", "Idempotency-Key must not exceed 255 characters", 400)
    return cleaned


def aggregate_order_items(items: list[OrderItemRequest]) -> dict[UUID, int]:
    aggregated: dict[UUID, int] = {}
    for item in items:
        aggregated[item.menu_item_id] = aggregated.get(item.menu_item_id, 0) + item.quantity
    return aggregated


def compute_order_request_hash(payload: CreateOrderRequest) -> str:
    aggregated = aggregate_order_items(payload.items)
    canonical_payload = {
        "restaurant_id": str(payload.restaurant_id),
        "items": [
            {"menu_item_id": str(menu_item_id), "quantity": quantity}
            for menu_item_id, quantity in sorted(aggregated.items(), key=lambda pair: str(pair[0]))
        ],
        "delivery_location": {
            "lat": float(payload.delivery_location.lat),
            "lng": float(payload.delivery_location.lng),
        },
        "delivery_address": payload.delivery_address.strip() if payload.delivery_address else None,
    }
    encoded = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def get_existing_idempotent_order(
    db: Session,
    customer_id: UUID,
    idempotency_key: str,
    request_hash: str,
) -> Order | None:
    existing = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.customer_id == customer_id, Order.idempotency_key == idempotency_key)
    )
    if existing is None:
        return None
    if existing.request_hash != request_hash:
        raise IdempotencyKeyReusedError()
    return existing
