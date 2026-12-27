"""Short, read-only snapshots shared by customer tools and operations."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import batched
from types import SimpleNamespace
from uuid import UUID

from redis.exceptions import RedisError
from sqlalchemy import and_, func, select, text

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.core.exceptions import InsufficientPermissionsError, OrderNotFoundError
from app.core.order_state_machine import validate_order_ownership
from app.core.redis import (get_redis_client, rider_location_key, rider_online_key,
                            riders_geo_key, riders_last_seen_key)
from app.database import SessionLocal
from app.models import (DeliveryOffer, DispatchOutbox, OfferStatus, Order, OrderStatus as Stage,
                        OutboxStatus, Payment, PaymentStatus, Restaurant, UserRole)
from app.schemas.delay import DelayRow
from app.schemas.support import (DispatchResult, ETAResult, HistoryItem, HistoryResult,
                                 LocationResult, PaymentResult, StatusResult)
from app.services.delay_service import classify_delay, minutes
from app.services.dispatch_ranking import active_routes
from app.services.dispatch_locks import db_now
from app.services.eta_service import calculate_tracking_eta
from app.services.geo_service import eligible_rider_rows
from app.services.order_service import get_order_history
from app.services.payment_service import get_order_payment_status
from app.services.tracking_service import parse_location

log = logging.getLogger(__name__)
TERMINAL = (Stage.DELIVERED, Stage.CANCELLED)


@dataclass(frozen=True)
class Scope:
    customer_id: UUID
    order_id: UUID


@dataclass(frozen=True)
class Facts:
    scope: Scope
    now: datetime
    status: StatusResult
    payment: PaymentResult
    location: LocationResult
    eta: ETAResult
    dispatch: DispatchResult | None
    history: HistoryResult | None


def status_of(order):
    return StatusResult(rider_assigned=order.rider_id is not None,
                        **{k: getattr(order, k) for k in StatusResult.model_fields if k != "rider_assigned"})


def timeline(db, user, order, payment, now):
    _, changes = get_order_history(db, order.id, user)
    # Stop open intervals at cancellation. A missing end for a past stage is unknown.
    def duration(start, end, current):
        return minutes(start, end or (now if current else None))

    return HistoryResult(
        history=[HistoryItem(status=h.new_status, time=h.changed_at) for h in changes],
        durations_minutes={
            "acceptance": duration(payment.paid_at, order.accepted_at, order.status == Stage.PLACED),
            "preparation": duration(order.accepted_at, order.ready_at, order.status == Stage.ACCEPTED),
            "assignment": duration(order.ready_at, order.assigned_at, order.status == Stage.READY and not order.rider_id),
            "pickup": duration(order.assigned_at, order.picked_up_at, order.status == Stage.READY),
            "delivery": duration(order.picked_up_at, order.delivered_at, order.status == Stage.PICKED_UP),
        })


def locations(orders):
    ids = list({o.rider_id for o in orders if o.rider_id and o.status in (Stage.READY, Stage.PICKED_UP)})
    if not ids:
        return {}
    try:
        pipe = get_redis_client().pipeline(transaction=False)
        for rid in ids:
            pipe.exists(rider_online_key(rid))
            pipe.hgetall(rider_location_key(rid))
            pipe.zscore(riders_last_seen_key(), str(rid))
        return {rid: parse_location(rid, *row) for rid, row in zip(ids, batched(pipe.execute(), 3))}
    except RedisError:
        log.warning("REDIS_UNAVAILABLE support presence")
        return {}


def tracking(order, restaurant, samples, now, stops=()):
    sample, last = samples.get(order.rider_id, (None, None))
    view = SimpleNamespace(stops=stops, id=order.id, status=order.status, rider_id=order.rider_id,
                           pickup=(restaurant.latitude, restaurant.longitude),
                           destination=(order.delivery_latitude, order.delivery_longitude))
    result = calculate_tracking_eta(view, sample=sample, last_seen=last, now=now)
    online = None
    if result.is_rider_online:
        online = True
    elif last and (now - last).total_seconds() >= settings.rider_location_ttl_seconds:
        online = False
    return (LocationResult(rider_assigned=bool(order.rider_id), is_online=online,
                           last_location_at=result.last_location_at, distance_km=result.distance_km),
            ETAResult(eta_minutes=result.eta_minutes, distance_km=result.distance_km,
                      estimated_arrival_at=result.estimated_arrival_at, location_fresh=online is True))


def availability(db, restaurants):
    if not restaurants:
        return {}
    try:
        client = get_redis_client()
        pipe = client.pipeline(transaction=False)
        for r in restaurants.values():
            pipe.geosearch(riders_geo_key(), longitude=r.longitude, latitude=r.latitude,
                           radius=settings.dispatch_max_radius_km, unit="km")
        nearby = {key: {UUID(str(rid)) for rid in matches}
                  for key, matches in zip(restaurants, pipe.execute())}
        eligible = set()
        for group in batched(set().union(*nearby.values()), 1000):
            online = client.mget([rider_online_key(rid) for rid in group])
            ids = [rid for rid, present in zip(group, online) if present is not None]
            if ids:
                eligible.update(row.id for row in eligible_rider_rows(db, ids)
                                if row.active_orders + row.reserved < row.capacity)
        return {key: bool(ids & eligible) for key, ids in nearby.items()}
    except (RedisError, ValueError):
        log.warning("REDIS_UNAVAILABLE support availability")
        return {}


def dispatch_batch(db, rows, now):
    ids = [o.id for o, _, _ in rows]
    offer = DeliveryOffer
    pending = offer.status == OfferStatus.PENDING
    counts = db.execute(select(
        offer.order_id,
        func.count().filter(pending, offer.expires_at > now),
        func.count().filter((offer.status == OfferStatus.EXPIRED) | (pending & (offer.expires_at <= now))),
        func.count().filter(offer.status == OfferStatus.REJECTED),
        func.count().filter(offer.status == OfferStatus.ACCEPTED),
    ).where(offer.order_id.in_(ids)).group_by(offer.order_id))
    offers = {key: values for key, *values in counts}
    awaiting = [(o, r) for o, r, _ in rows if o.status == Stage.READY and not o.rider_id]
    backlog = set()
    if awaiting:
        out = DispatchOutbox
        latest = select(out.aggregate_id, out.status, out.next_attempt_at, out.lease_expires_at,
                        out.retry_count).where(out.aggregate_id.in_([o.id for o, _ in awaiting])).distinct(
                            out.aggregate_id).order_by(out.aggregate_id, out.created_at.desc(), out.id.desc())
        cutoff = now - timedelta(minutes=settings.rider_assignment_sla_minutes)
        for key, state, due, lease, retries in db.execute(latest):
            if (state == OutboxStatus.FAILED
                    or (state == OutboxStatus.PENDING and (due < cutoff or retries >= 2))
                    or (state == OutboxStatus.PROCESSING and lease and lease < now)):
                backlog.add(key)
    available = availability(db, {r.id: r for o, r in awaiting})
    result = {}
    for o, _, _ in rows:
        active, expired, rejected, accepted = offers.get(o.id, (0, 0, 0, 0))
        state = ("CLOSED" if o.status in TERMINAL else "ASSIGNED" if o.rider_id else
                 "OFFER_PENDING" if active else "WAITING" if o.status == Stage.READY else "NOT_READY")
        result[o.id] = DispatchResult(
            rider_assigned=bool(o.rider_id), pending_offers=active, expired_offers=expired,
            rejected_offers=rejected, accepted_offers=accepted, dispatch_state=state,
            waiting_minutes=minutes(o.ready_at, o.assigned_at or (now if state in ("WAITING", "OFFER_PENDING") else None)),
            eligible_riders_available=available.get(o.restaurant_id) if state in ("WAITING", "OFFER_PENDING") else None,
            dispatch_backlog=o.id in backlog)
    return result


def read_support(credentials, request, expected_scope=None):
    from app.ai.intent_classifier import classify, required_tools

    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        user = get_current_user(credentials, db)
        if user.role != UserRole.CUSTOMER:
            raise InsufficientPermissionsError()
        order = db.get(Order, request.order_id)
        if order is None:
            raise OrderNotFoundError()
        validate_order_ownership(user, order)
        scope = Scope(user.id, order.id)
        if expected_scope is not None and scope != expected_scope:
            raise InsufficientPermissionsError()
        intent = classify(request.question)
        names = required_tools(intent)
        payment = PaymentResult(**get_order_payment_status(db, order.id, user))
        restaurant = db.get(Restaurant, order.restaurant_id)
        samples = locations([order]) if "get_rider_location" in names else {}
        now = db_now(db)
        routes = active_routes(db, [order.rider_id]) if samples else {}
        location, eta = tracking(order, restaurant, samples, now, routes.get(order.id, ()))
        dispatch = history = None
        if "get_dispatch_status" in names:
            dispatch = dispatch_batch(db, [(order, restaurant, payment.paid_at)], now)[order.id]
        if "get_order_history" in names:
            history = timeline(db, user, order, payment, now)
        return intent, Facts(scope, now, status_of(order), payment, location, eta, dispatch, history)


def active_delays(db, restaurant_id=None):
    query = (select(Order, Restaurant, Payment.paid_at)
             .join(Restaurant, Order.restaurant_id == Restaurant.id)
             .outerjoin(Payment, and_(Payment.order_id == Order.id, Payment.status == PaymentStatus.SUCCEEDED))
             .where(Order.status.notin_(TERMINAL)).order_by(Order.id))
    if restaurant_id:
        query = query.where(Order.restaurant_id == restaurant_id)
    now = db_now(db)
    # One streamed SELECT provides a consistent population, including orders nobody asked about.
    for rows in db.execute(query.execution_options(yield_per=250)).partitions():
        dispatch = dispatch_batch(db, rows, now)
        samples = locations([o for o, _, _ in rows])
        for order, restaurant, paid_at in rows:
            payment = PaymentResult(payment_status=order.payment_status, paid_at=paid_at, amount=order.total)
            location, _ = tracking(order, restaurant, samples, now)
            delay = classify_delay(status_of(order), payment, location, dispatch[order.id], now)
            yield DelayRow(order_id=order.id, status=order.status, **delay.model_dump())
