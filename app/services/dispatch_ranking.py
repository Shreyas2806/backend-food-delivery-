"""Rank the current candidate page. Final reservation checks stay under SQL locks."""
from collections import Counter, defaultdict
from time import monotonic

from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.core.config import settings
from app.core.metrics import metric
from app.core.redis import riders_geo_key
from app.models import DeliveryOffer, OfferStatus, Order, OrderStatus, PaymentStatus, Restaurant
from app.services.bonus_features import (batch_is_feasible, batch_score, geographical_zone,
                                         surge_dispatch_score, surge_pressure)
from app.services.geo_service import haversine_km

_surge_demand_cache = {}
_SURGE_DEMAND_CACHE_SECONDS = 0.5


def _fresh_surge_demand(db, now):
    cache_key = (settings.surge_zone_grid_degrees,)
    cached = _surge_demand_cache.get(cache_key)
    current = monotonic()
    if cached and cached[0] > current:
        return cached[1].copy()

    demand = Counter()
    for lat, lng, count in db.execute(
            select(Restaurant.latitude, Restaurant.longitude, func.count(Order.id))
            .join(Order, Order.restaurant_id == Restaurant.id)
            .where(Order.status == OrderStatus.READY, Order.rider_id.is_(None),
                   Order.payment_status == PaymentStatus.SUCCEEDED,
                   ~select(DeliveryOffer.id).where(DeliveryOffer.order_id == Order.id,
                       DeliveryOffer.status == OfferStatus.PENDING, DeliveryOffer.expires_at > now).exists())
            .group_by(Restaurant.id)):
        demand[geographical_zone(lat, lng)] += count
    _surge_demand_cache[cache_key] = (current + _SURGE_DEMAND_CACHE_SECONDS, demand)
    return demand


def shared_route(first, second, kitchen, other, wait):
    a = (kitchen.latitude, kitchen.longitude)
    b = (other.latitude, other.longitude)
    x = (first.delivery_latitude, first.delivery_longitude)
    y = (second.delivery_latitude, second.delivery_longitude)
    ab, bx, xy = haversine_km(*a, *b), haversine_km(*b, *x), haversine_km(*x, *y)
    ax, by = haversine_km(*a, *x), haversine_km(*b, *y)
    shared = ab + bx + xy
    extra = max(0, ab + bx - ax, shared - by)
    minutes = extra * settings.eta_road_distance_factor * 60 / settings.eta_default_speed_kmph
    if not batch_is_feasible(a, x, b, y, same_restaurant=kitchen.id == other.id,
                             added_delay_minutes=minutes):
        return None
    score = batch_score(ax + by, shared, minutes, wait)
    return score, ax + by - shared, minutes


def active_routes(db, rider_ids):
    """Derive private ordered stops from overlapping accepted offers. Never serialize these."""
    if not settings.enable_order_batching or not rider_ids:
        return {}
    groups = defaultdict(list)
    rows = db.execute(select(Order, Restaurant, DeliveryOffer.offered_at)
        .join_from(Order, Restaurant, Restaurant.id == Order.restaurant_id)
        .join(DeliveryOffer, DeliveryOffer.order_id == Order.id)
        .where(Order.rider_id.in_(rider_ids), Order.rider_id == DeliveryOffer.rider_id,
               DeliveryOffer.status == OfferStatus.ACCEPTED,
               Order.status.in_((OrderStatus.READY, OrderStatus.PICKED_UP)))
        .order_by(DeliveryOffer.offered_at, Order.id))
    for job, kitchen, offered in rows:
        groups[job.rider_id].append((job, kitchen, offered))
    routes = {}
    for group in groups.values():
        if len(group) != 2:
            continue
        (a, first, _), (b, second, offered) = group
        if a.picked_up_at and a.picked_up_at < offered:
            continue
        wait = max(0, (offered-b.ready_at).total_seconds()/60) if b.ready_at else 0
        plan = shared_route(a, b, first, second, wait)
        if not plan or plan[0] <= 0:
            continue
        pickups = [(shop.latitude, shop.longitude) for job, shop, _ in group if job.status == OrderStatus.READY]
        routes[a.id] = tuple(pickups + [(a.delivery_latitude, a.delivery_longitude)])
        routes[b.id] = routes[a.id] + ((b.delivery_latitude, b.delivery_longitude),)
    return routes


def rank(db, client, order, candidates, now):
    if not candidates or not (settings.enable_order_batching or settings.enable_surge_aware_dispatch):
        return candidates
    ids = [row["rider_id"] for row in candidates]
    shop = db.get(Restaurant, order.restaurant_id)
    wait = max(0, (now - (order.ready_at or now)).total_seconds() / 60)
    partners = defaultdict(list)
    if settings.enable_order_batching:
        # Group overlapping live reservations without changing per-order accept/reject semantics.
        for rid, job, kitchen in db.execute(
            select(DeliveryOffer.rider_id, Order, Restaurant)
            .join_from(DeliveryOffer, Order, Order.id == DeliveryOffer.order_id)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(DeliveryOffer.rider_id.in_(ids), Order.status == OrderStatus.READY,
                   Order.payment_status == PaymentStatus.SUCCEEDED, Order.id != order.id,
                   ((DeliveryOffer.status == OfferStatus.PENDING) & (DeliveryOffer.expires_at > now)) |
                   ((DeliveryOffer.status == OfferStatus.ACCEPTED) & (Order.rider_id == DeliveryOffer.rider_id)))):
            partners[rid].append((job, kitchen))

    pressure = {}
    if settings.enable_surge_aware_dispatch:
        # Demand is a short-lived advisory snapshot; rider positions and supply remain live.
        try:
            positions = client.geopos(riders_geo_key(), *map(str, ids))
        except RedisError:
            # Ranking is optional. Reservation still requires a successful live presence check.
            positions = [None] * len(ids)
        zones = {rid: geographical_zone(pos[1], pos[0]) for rid, pos in zip(ids, positions) if pos}
        home = geographical_zone(shop.latitude, shop.longitude)
        demand = _fresh_surge_demand(db, now)
        supply = Counter()
        for row in candidates:
            supply[zones.get(row["rider_id"])] += row["remaining_capacity"]
        for rid, zone in zones.items():
            local = surge_pressure(demand[home], supply[home])
            cost = surge_pressure(demand[zone], supply[zone]) if zone != home else 0
            pressure[rid] = max(0, min(4, local if zone == home else local * .5 - cost))
        metric("surge", zone=home, demand=demand[home], supply=supply[home], wait_min=wait)

    def value(row):
        rid, km = row["rider_id"], row["distance_km"]
        # As waiting approaches the assignment SLA, nearest pickup takes precedence.
        weight = max(0, 1 - wait/settings.rider_assignment_sla_minutes)
        score = surge_dispatch_score(km, wait, pressure.get(rid, 0) * weight, 1)
        score -= km * 60 / settings.eta_default_speed_kmph * .05
        if len(partners[rid]) == 1:
            job, kitchen = partners[rid][0]
            plan = shared_route(job, order, kitchen, shop, wait)
            metric("batch_candidate", feasible=bool(plan))
            if plan and plan[0] > 0:
                row["batch"] = plan
                score += min(1, plan[0]) * weight
        return score

    return sorted(candidates, key=value, reverse=True)
