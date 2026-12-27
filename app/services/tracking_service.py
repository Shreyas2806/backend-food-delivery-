"""Short-lived authorized reads and stream-local tracking state."""
import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.exceptions import (
    AppError, InsufficientPermissionsError, InvalidJWTError, OrderAccessDeniedError, OrderNotFoundError,
)
from app.core.redis import rider_location_key, rider_online_key, riders_last_seen_key
from app.database import SessionLocal
from app.models import Order, OrderStatus, Restaurant, User, UserRole
from app.realtime.connection_manager import Client
from app.realtime.sse import format_sse_event, send_heartbeat
from app.schemas.tracking import LocationSample
from app.services.dispatch_ranking import active_routes
from app.services.eta_service import calculate_tracking_eta, fresh, freshness_seconds, movement_speed

TERMINAL = (OrderStatus.CANCELLED, OrderStatus.DELIVERED)


@dataclass(frozen=True)
class Access:
    order_id: UUID
    user_id: UUID
    role: str
    expires: float


@dataclass(frozen=True)
class TrackedOrder:
    id: UUID
    status: OrderStatus
    rider_id: UUID | None
    pickup: tuple[float, float]
    destination: tuple[float, float]
    accepted_at: datetime | None
    ready_at: datetime | None
    assigned_at: datetime | None
    picked_up_at: datetime | None
    stops: tuple = ()


def _read_batch(keys):
    with SessionLocal() as db:
        users = {row.id: row for row in db.execute(
            select(User.id, User.role, User.is_active).where(User.id.in_({k.user_id for k in keys}))
        )}
        orders = {row.id: row for row in db.execute(
            select(Order.id, Order.customer_id, Order.status, Order.rider_id,
                   Order.delivery_latitude, Order.delivery_longitude, Restaurant.latitude, Restaurant.longitude,
                   Order.accepted_at, Order.ready_at, Order.assigned_at, Order.picked_up_at)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(Order.id.in_({k.order_id for k in keys}))
        )}
        routes = active_routes(db, {o.rider_id for o in orders.values() if o.rider_id and o.status not in TERMINAL})
    result = []
    for key in keys:
        user = users.get(key.user_id)
        order = orders.get(key.order_id)
        if not user or not user.is_active or user.role != key.role or time.time() >= key.expires:
            result.append(InvalidJWTError())
        elif user.role not in (UserRole.ADMIN, UserRole.CUSTOMER):
            result.append(InsufficientPermissionsError())
        elif not order:
            result.append(OrderNotFoundError())
        elif user.role != UserRole.ADMIN and order.customer_id != user.id:
            result.append(OrderAccessDeniedError())
        else:
            result.append(TrackedOrder(
                order.id, order.status, order.rider_id, (order.latitude, order.longitude),
                (order.delivery_latitude, order.delivery_longitude),
                order.accepted_at, order.ready_at, order.assigned_at, order.picked_up_at, routes.get(order.id, ()),
            ))
    return result


class TrackingReader:
    """Combine simultaneous authorization/reconciliation reads within one event loop."""
    def __init__(self):
        self.pending = []
        self.task = None

    async def read(self, key):
        future = asyncio.get_running_loop().create_future()
        self.pending.append((key, future))
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self._flush())
        return await future

    async def _flush(self):
        while self.pending:
            await asyncio.sleep(.002)
            batch, self.pending = self.pending[:256], self.pending[256:]
            try:
                rows = await run_in_threadpool(_read_batch, [key for key, _ in batch])
            except Exception as exc:
                rows = [exc] * len(batch)
            for (_, future), value in zip(batch, rows):
                if not future.done():
                    if isinstance(value, Exception):
                        future.set_exception(value)
                    else:
                        future.set_result(value)


async def latest_location(hub, rider_id):
    async with hub.read_slots:
        async with hub.redis.pipeline(transaction=True) as pipe:
            pipe.exists(rider_online_key(rider_id))
            pipe.hgetall(rider_location_key(rider_id))
            pipe.zscore(riders_last_seen_key(), str(rider_id))
            present, fields, score = await pipe.execute()
    return parse_location(rider_id, present, fields, score)


def parse_location(rider_id, present, fields, score):
    """Decode the same GPS snapshot from the sync or asyncio Redis client."""
    if fields and "rider_id" in fields:
        fields = {key.encode(): value for key, value in fields.items()}
    try:
        last = datetime.fromtimestamp(score, timezone.utc) if score is not None else None
        if not present or not fields:
            return None, last
        sample = LocationSample(
            event="rider.location.updated", rider_id=fields[b"rider_id"], lat=fields[b"lat"],
            lng=fields[b"lng"], timestamp=fields[b"updated_at"],
        )
        if sample.rider_id != rider_id or sample.timestamp > datetime.now(timezone.utc):
            return None, None
        return sample, sample.timestamp
    except (KeyError, ValueError, TypeError, OSError, OverflowError):
        return None, None


class TrackingState:
    def __init__(self):
        self.location = None
        self.last = None
        self.speed = None
        self.unavailable = False

    def update(self, point, last, now):
        if point and self.last and point.timestamp < self.last:
            return
        if not fresh(point, now):
            self.location = self.speed = None
            if last and (self.last is None or last > self.last):
                self.last = last
            return
        if not self.location or point.timestamp > self.location.timestamp:
            self.speed = movement_speed(self.location, point, self.speed)
            self.location = point
            self.last = point.timestamp

    def render(self, order):
        payload = calculate_tracking_eta(order, self.location, self.speed, self.last, self.unavailable)
        if self.unavailable:
            payload.message = "Live tracking temporarily unavailable"
        return payload


def event_names(previous, current, restored=False):
    if previous is None or (restored and current.status not in TERMINAL):
        yield "snapshot"
        if current.message:
            yield "tracking_unavailable"
        return
    if current.status in TERMINAL:
        yield current.status.value.lower()
        return
    if previous.status != current.status:
        yield "order_status"
    if previous.rider_id != current.rider_id and current.rider_id:
        yield "rider_assigned"
    if current.message:
        if not previous.message:
            yield "tracking_unavailable"
        return
    if previous.message:
        yield "snapshot"
        return
    if previous.is_rider_online != current.is_rider_online and current.rider_id:
        yield "rider_online" if current.is_rider_online else "rider_offline"
    if current.location and (previous.last_location_at != current.last_location_at or
                             previous.rider_id != current.rider_id):
        yield "location_update"
    if previous.eta_minutes != current.eta_minutes or previous.distance_km != current.distance_km:
        yield "eta_update"


async def stream_order_tracking(hub, reader, access, order):
    client = Client(order.id)
    state = TrackingState()
    previous = None
    interval = min(settings.tracking_reconcile_interval_seconds, settings.tracking_auth_recheck_seconds)
    next_check = time.monotonic() + interval
    heartbeat = time.monotonic() + settings.tracking_heartbeat_seconds
    signal = "sync"
    if order.status in TERMINAL:
        if time.time() < access.expires:
            yield format_sse_event("snapshot", state.render(order))
        return
    hub.register(client)
    try:
        while not hub.closing and time.time() < access.expires:
            if signal == "close":
                break
            now = datetime.now(timezone.utc)
            if signal == "down":
                state = TrackingState()
                state.unavailable = True
            elif isinstance(signal, LocationSample) and time.monotonic() < next_check:
                if (signal.rider_id != client.rider_id or state.unavailable or hub.failed
                        or not fresh(signal, now) or (state.last and signal.timestamp <= state.last)):
                    signal = None
                    continue
                state.update(signal, signal.timestamp, now)
            elif signal in ("sync", "restored") or time.monotonic() >= next_check:
                if previous is None:
                    await hub.ready(client)
                order = await reader.read(access)
                if order.status in TERMINAL:
                    state = TrackingState()
                    hub.switch_rider(client, None)
                else:
                    rider_id = order.rider_id if order.status in (OrderStatus.READY, OrderStatus.PICKED_UP) else None
                    if client.rider_id != rider_id:
                        state = TrackingState()
                        hub.switch_rider(client, rider_id)
                    state.unavailable = not await hub.ready(client)
                    if rider_id and not state.unavailable:
                        try:
                            point, last = await latest_location(hub, rider_id)
                            state.update(point, last, datetime.now(timezone.utc))
                        except (RedisError, OSError, TimeoutError):
                            state.unavailable = True
                    if state.unavailable:
                        state.location = state.speed = None
                next_check = time.monotonic() + interval
            if state.location and not fresh(state.location, datetime.now(timezone.utc)):
                state.location = state.speed = None
            payload = state.render(order)
            if time.time() >= access.expires or hub.closing:
                return
            if client.controls and payload.location:
                # While awaiting Redis a newer order change may have arrived.
                # Process it before sending coordinates or advancing our baseline.
                signal = await client.receive(0)
                continue
            if previous is not None and previous.status != payload.status and signal != "restored":
                # A fast restaurant can advance twice within one batched DB read.
                # Preserve confirmed intermediate steps without sharing historical GPS.
                for status, changed in ((OrderStatus.ACCEPTED, order.accepted_at),
                                        (OrderStatus.READY, order.ready_at),
                                        (OrderStatus.PICKED_UP, order.picked_up_at)):
                    if changed and previous.timestamp < changed and status != order.status:
                        intermediate = payload.model_copy(update={
                            "status": status, "timestamp": changed, "tracking_stage": status.value,
                            "location": None, "eta_minutes": None, "distance_km": None,
                            "estimated_arrival_at": None, "is_rider_online": None, "last_location_at": None,
                            "rider_id": order.rider_id if order.assigned_at and order.assigned_at <= changed else None,
                        })
                        yield format_sse_event("order_status", intermediate)
            for name in event_names(previous, payload, signal == "restored"):
                if time.time() >= access.expires or hub.closing:
                    return
                if client.controls and payload.location and name in ("location_update", "eta_update"):
                    break
                yield format_sse_event(name, payload, retry=previous is None and name == "snapshot")
            previous = payload
            if order.status in TERMINAL:
                return
            if time.monotonic() >= heartbeat:
                yield send_heartbeat()
                heartbeat = time.monotonic() + settings.tracking_heartbeat_seconds
            timeout = min(access.expires - time.time(), next_check - time.monotonic(), heartbeat - time.monotonic())
            if state.location:
                age = (datetime.now(timezone.utc) - state.location.timestamp).total_seconds()
                timeout = min(timeout, freshness_seconds() - age)
            signal = await client.receive(max(0, timeout))
    except (AppError, SQLAlchemyError):
        # Headers are already sent. Fail closed if authorization cannot be established.
        return
    finally:
        hub.remove(client)
