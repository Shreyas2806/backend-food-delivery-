"""Run real evaluation orders and consume their customer streams over HTTP."""
import argparse
import asyncio
import json
import math
import os
import random
import time
from collections import Counter
from datetime import datetime
from uuid import uuid4

import httpx
from dotenv import load_dotenv

if __package__:
    from .simulate_dispatch import signed
else:
    from simulate_dispatch import signed


def auth(actor):
    return {"Authorization": "Bearer " + actor["token"]}


async def api(http, path, actor=None, method="POST", **kwargs):
    if actor:
        kwargs.setdefault("headers", {}).update(auth(actor))
    response = await http.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()


async def read_events(response):
    response.raise_for_status()
    if not response.headers.get("content-type", "").startswith("text/event-stream"):
        raise ValueError("Expected an SSE response")
    kind, data = None, []
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            kind = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line:
            if data:
                yield kind, json.loads("\n".join(data))
            kind, data = None, []


def distribution(values):
    if not values:
        return None
    values = sorted(values)
    return {f"p{p}": round(1000 * values[math.ceil(len(values) * p / 100) - 1], 2) for p in (50, 95, 99)}


class Metrics:
    def __init__(self):
        self.counts = Counter({name: 0 for name in (
            "attempted", "connected", "failed", "active", "peak_active", "unexpected_disconnects",
            "reconnections", "location_update", "order_status", "tracking_unavailable",
        )})
        self.sent = {}
        self.in_transit = set()
        self.received = []
        self.initial = []
        self.finals = set()
        self.closed = set()
        self.snapshots = set()

    def report(self, expected):
        latency = [end - self.sent[key] for key, end in self.received if key in self.sent]
        live = [end - self.sent[key] for key, end in self.received if key in self.in_transit]
        print(json.dumps(dict(
            self.counts, live_gps_ms=distribution(live), live_gps_events=len(live), initial_snapshot_ms=distribution(self.initial),
            gps_post_to_event_ms=distribution(latency), matched_gps_events=len(latency),
            missed_final_states=expected - len(self.finals), missing_clean_closes=expected - len(self.closed),
            server_redis_errors=None, db_pool_usage=None, server_memory=None,
        ), indent=2))


async def watch(http, job, device, metrics, args):
    path = f"/api/orders/{job['id']}/track"
    reconnect = args.simulate_reconnect
    for attempt in range(4):
        metrics.counts["attempted"] += 1
        active = terminal = intentional = False
        started = time.monotonic()
        try:
            async with http.stream("GET", path, headers=auth(job["customer"])) as response:
                async for kind, body in read_events(response):
                    received = time.monotonic()
                    if body["order_id"] != job["id"]:
                        raise AssertionError("Received another customer's order")
                    if not active:
                        if kind != "snapshot":
                            raise AssertionError("Stream did not start with a snapshot")
                        metrics.initial.append(received - started)
                        metrics.snapshots.add(device)
                        active = True
                        metrics.counts["active"] += 1
                        metrics.counts["connected"] += 1
                        metrics.counts["peak_active"] = max(metrics.counts["active"], metrics.counts["peak_active"])
                        if attempt:
                            metrics.counts["reconnections"] += 1
                    if terminal:
                        raise AssertionError("Data after terminal event")
                    metrics.counts[kind] += 1
                    if kind == "location_update":
                        key = body["rider_id"], body["last_location_at"]
                        metrics.received.append((key, received))
                    if not args.quiet:
                        print(f"[{body['timestamp']}] device={device} {kind} {body['status']} "
                              f"ETA={body['eta_minutes']} min distance={body['distance_km']} km", flush=True)
                    if body["status"] in ("DELIVERED", "CANCELLED"):
                        if body["status"] != "DELIVERED" or body["location"] is not None or body["eta_minutes"] != 0:
                            raise AssertionError("Invalid final state")
                        terminal = True
                        metrics.finals.add(device)
                    elif reconnect and kind == "location_update":
                        intentional, reconnect = True, False
                        break
                if terminal:
                    metrics.closed.add(device)
                    return
        except httpx.HTTPError:
            if terminal:
                raise
        finally:
            if active:
                metrics.counts["active"] -= 1
        if not active:
            metrics.counts["failed"] += 1
        elif not intentional:
            metrics.counts["unexpected_disconnects"] += 1
        await asyncio.sleep(1.5 * args.interval if intentional else 1)
    raise RuntimeError("SSE reconnect limit reached")


async def gps(http, rider, position, metrics, *, live=False):
    start = time.monotonic()
    result = await api(http, f"/api/riders/{rider['id']}/location", rider,
                       json={"lat": position[0], "lng": position[1]})
    metrics.sent[(rider["id"], result["last_seen"])] = start
    if live:
        metrics.in_transit.add((rider["id"], result["last_seen"]))


async def setup(http, args, metrics):
    rng = random.Random(args.seed)
    lat, lng = 12.9716, 77.5946
    actors = await api(http, "/api/eval/actors", json={
        "customers": args.customers, "restaurants": 1, "riders": args.customers,
        "near": {"lat": lat, "lng": lng}, "rider_capacity": 1,
    })
    owner = actors["restaurants"][0]
    restaurant = await api(http, "/api/restaurants/me", owner, method="GET")
    pickup = restaurant["latitude"], restaurant["longitude"]
    riders = actors["riders"]
    for rider in riders:
        rider["start"] = (pickup[0] - rng.uniform(.0008, .0014), pickup[1])
    await asyncio.gather(*(gps(http, r, r["start"], metrics) for r in riders))
    menu = await api(http, f"/api/restaurants/{owner['id']}/menu", method="GET")

    async def create(customer):
        destination = (pickup[0] + rng.uniform(.002, .004), pickup[1] + .001)
        order = await api(http, "/api/orders", customer, headers={"Idempotency-Key": uuid4().hex}, json={
            "restaurant_id": owner["id"], "items": [{"menu_item_id": menu[0]["id"], "quantity": 1}],
            "delivery_location": {"lat": destination[0], "lng": destination[1]},
        })
        payment = await api(http, "/api/payments/webhook", **signed(order, os.environ["PAYMENT_WEBHOOK_SECRET"]))
        if payment["payment_status"] != "SUCCEEDED":
            raise RuntimeError("Payment was not confirmed")
        return dict(id=order["id"], owner=owner, customer=customer, pickup=pickup, destination=destination)

    jobs = await asyncio.gather(*(create(c) for c in actors["customers"]))
    return jobs, riders


async def transition(http, job, status):
    actor = job["owner"] if status in ("ACCEPTED", "READY") else job["rider"]
    await api(http, f"/api/orders/{job['id']}/status", actor, json={"status": status})


async def assign(http, jobs, riders):
    for status in ("ACCEPTED", "READY"):
        await asyncio.gather(*(transition(http, job, status) for job in jobs))
    waiting = {job["id"]: job for job in jobs}

    async def take(rider):
        path = f"/api/riders/{rider['id']}/offers"
        offers = await api(http, path, rider, method="GET")
        for offer in offers["offers"]:
            if offer["order_id"] in waiting:
                await api(http, path + "/" + offer["offer_id"] + "/accept", rider)
                waiting.pop(offer["order_id"])["rider"] = rider

    async with asyncio.timeout(45):
        while waiting:
            await asyncio.gather(*(take(r) for r in riders))
            if waiting:
                await asyncio.sleep(.4)


async def travel(http, job, args, metrics):
    rider = job["rider"]
    steps = max(2, round(args.duration / args.interval))
    to_pickup = max(1, steps // 3)

    async def leg(origin, end, count):
        for i in range(1, count + 1):
            await asyncio.sleep(args.interval)
            point = tuple(a + (b - a) * i / count for a, b in zip(origin, end))
            await gps(http, rider, point, metrics, live=True)

    await leg(rider["start"], job["pickup"], to_pickup)
    await transition(http, job, "PICKED_UP")
    if args.simulate_offline:
        await asyncio.sleep(62)
        await gps(http, rider, job["pickup"], metrics)
    if args.simulate_stop:
        for _ in range(3):
            await asyncio.sleep(args.interval)
            await gps(http, rider, job["pickup"], metrics)
    await leg(job["pickup"], job["destination"], steps - to_pickup)
    await transition(http, job, "DELIVERED")


async def run(args):
    metrics = Metrics()
    limits = httpx.Limits(max_connections=args.connections + 40, max_keepalive_connections=30)
    timeout = httpx.Timeout(20, read=max(40, args.interval * 3))
    async with httpx.AsyncClient(base_url=args.base_url, timeout=timeout, limits=limits, trust_env=False) as http:
        jobs, riders = await setup(http, args, metrics)
        watchers = [asyncio.create_task(watch(http, jobs[i % len(jobs)], i, metrics, args))
                    for i in range(args.connections)]
        try:
            async with asyncio.timeout(35):
                while len(metrics.snapshots) < args.connections:
                    for task in watchers:
                        if task.done():
                            task.result()
                    await asyncio.sleep(.1)
            await asyncio.gather(*(gps(http, r, r["start"], metrics) for r in riders))
            await assign(http, jobs, riders)
            await asyncio.gather(*(travel(http, job, args, metrics) for job in jobs))
            async with asyncio.timeout(30):
                await asyncio.gather(*watchers)
            if len(metrics.closed) != args.connections:
                raise RuntimeError("Missing terminal stream completion")
        finally:
            for task in watchers:
                task.cancel()
            await asyncio.gather(*watchers, return_exceptions=True)
            metrics.report(args.connections)


def main(load=False):
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("SIMULATOR_BASE_URL", "http://localhost:8000"))
    parser.add_argument("--duration", type=float, default=120)
    parser.add_argument("--interval", "--location-interval", type=float, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--customers", type=int, default=None)
    parser.add_argument("--devices", type=int, default=1)
    parser.add_argument("--connections", type=int, default=10 if load else None)
    parser.add_argument("--simulate-stop", action="store_true")
    parser.add_argument("--simulate-offline", action="store_true")
    parser.add_argument("--simulate-reconnect", action="store_true")
    parser.add_argument("--quiet", action="store_true", default=load)
    args = parser.parse_args()
    if args.customers is None:
        args.customers = min(10, args.connections) if load else 1
    if args.connections is None:
        args.connections = args.customers * args.devices
    if not 1 <= args.customers <= min(1000, args.connections) or min(args.duration, args.interval) <= 0:
        parser.error("Use positive timings and 1 to 1000 customers with at least one connection per customer")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
