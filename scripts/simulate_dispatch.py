"""Concurrent HTTP workload with a read-only PostgreSQL audit of the generated IDs."""
import argparse
import asyncio
import hashlib
import hmac
import json
import os
import random
import subprocess
import time
from collections import Counter
from uuid import UUID, uuid4

import httpx
from dotenv import load_dotenv


def audit(order_ids, rider_ids):
    # Only validated UUID literals enter this read-only query. In a container use
    # psycopg. A host invocation can use the local Compose database via psql.
    def ids(values):
        return "ARRAY[" + ",".join(f"'{UUID(v)}'" for v in values) + "]::uuid[]"

    query = f"""
    WITH jobs AS (SELECT * FROM orders WHERE id = ANY({ids(order_ids)})),
    offers AS (SELECT f.* FROM delivery_offers f JOIN jobs j ON j.id=f.order_id),
    firsts AS (
      SELECT 1000*extract(epoch FROM min(f.offered_at)-j.ready_at) AS ms
      FROM jobs j JOIN offers f ON f.order_id=j.id GROUP BY j.id,j.ready_at
    ), fleet AS (
      SELECT * FROM riders WHERE id = ANY({ids(rider_ids)})
    ), intervals AS (
      SELECT f.rider_id, f.offered_at AS start_time,
        CASE WHEN f.status='ACCEPTED' THEN j.delivered_at
             ELSE least(f.expires_at,coalesce(f.rejected_at,f.expires_at)) END AS end_time
      FROM offers f JOIN jobs j ON j.id=f.order_id
    ), changes AS (
      SELECT rider_id,start_time AS t,1 AS delta FROM intervals UNION ALL
      SELECT rider_id,end_time,-1 FROM intervals WHERE end_time IS NOT NULL
    ), occupancy AS (
      SELECT rider_id,sum(delta) OVER (PARTITION BY rider_id ORDER BY t,delta ROWS UNBOUNDED PRECEDING) AS used
      FROM changes
    ), counters AS (
      SELECT r.id, r.active_orders, r.capacity,
        (SELECT count(*) FROM orders o WHERE o.rider_id=r.id AND o.status IN ('READY','PICKED_UP')) AS actual
      FROM fleet r
    )
    SELECT json_build_object(
      'assignment_mean_ms', (SELECT avg(1000*extract(epoch FROM assigned_at-ready_at)) FROM jobs),
      'assignment_p95_ms', (SELECT percentile_cont(.95) within group(order by 1000*extract(epoch FROM assigned_at-ready_at)) FROM jobs),
      'riders_used', (SELECT count(distinct rider_id) FROM jobs),
      'picked_up', (SELECT count(picked_up_at) FROM jobs),
      'created', (SELECT count(*) FROM jobs),
      'paid', (SELECT count(*) FROM jobs WHERE payment_status='SUCCEEDED'),
      'ready', (SELECT count(*) FROM jobs WHERE ready_at IS NOT NULL),
      'assigned', (SELECT count(*) FROM jobs WHERE rider_id IS NOT NULL),
      'delivered', (SELECT count(*) FROM jobs WHERE status='DELIVERED'),
      'pending', (SELECT count(*) FROM jobs WHERE status!='DELIVERED'),
      'unassigned_ready', (SELECT count(*) FROM jobs WHERE status='READY' AND rider_id IS NULL),
      'offers', (SELECT count(*) FROM offers),
      'accepted', (SELECT count(*) FROM offers WHERE status='ACCEPTED'),
      'expired', (SELECT count(*) FROM offers WHERE status='EXPIRED'),
      'rejected', (SELECT count(*) FROM offers WHERE status='REJECTED'),
      'duplicate_assignments', (SELECT count(*) FROM (
        SELECT order_id FROM offers WHERE status='ACCEPTED' GROUP BY order_id HAVING count(*)>1
      ) duplicates),
      'assignment_mismatches', (SELECT count(*) FROM jobs j LEFT JOIN offers f ON f.order_id=j.id
          AND f.status='ACCEPTED' WHERE j.rider_id IS DISTINCT FROM f.rider_id OR f.accepted_at>=f.expires_at),
      'capacity_violations', (SELECT count(*) FROM counters c WHERE active_orders<>actual OR
          active_orders NOT BETWEEN 0 AND capacity OR EXISTS (
            SELECT FROM occupancy o WHERE o.rider_id=c.id AND o.used>c.capacity)),
      'peak_slots_per_rider', (SELECT max(used) FROM occupancy),
      'active_at_end', (SELECT sum(active_orders) FROM fleet),
      'riders_reusing_capacity', (SELECT count(*) FROM (
         SELECT f.rider_id FROM offers f JOIN fleet r ON f.rider_id=r.id WHERE f.status='ACCEPTED'
         GROUP BY f.rider_id,r.capacity HAVING count(*)>r.capacity
      ) reused),
      'outside_fleet', (SELECT count(*) FROM offers WHERE rider_id NOT IN (SELECT id FROM fleet)),
      'first_offers', (SELECT count(*) FROM firsts),
      'avg_dispatch_ms', (SELECT round(avg(ms),2) FROM firsts),
      'p50_p95_p99_ms', (SELECT percentile_disc(ARRAY[0.5,0.95,0.99]) WITHIN GROUP (ORDER BY ms) FROM firsts),
      'avg_acceptance_ms', (SELECT round(avg(1000*extract(epoch FROM accepted_at-offered_at)),2) FROM offers)
    )
    """
    if os.getenv("SIMULATOR_BASE_URL") or os.getenv("SIMULATOR_DATABASE_URL"):
        import psycopg
        url = os.getenv("SIMULATOR_DATABASE_URL")
        options = {} if url else dict(host=os.getenv("DB_HOST", "db"), port=os.getenv("DB_PORT", "5432"),
                                      user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                                      dbname=os.environ["POSTGRES_DB"])
        with psycopg.connect(url or "", **options) as db:
            db.execute("SET TRANSACTION READ ONLY")
            result = db.execute(query).fetchone()[0]
    else:
        cmd = ["docker", "compose", "exec", "-T", "db", "sh", "-c",
               'psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"']
        result = json.loads(subprocess.check_output(cmd, input="BEGIN READ ONLY; " + query + "; ROLLBACK;", text=True))
    if result["created"] != len(order_ids):
        raise RuntimeError("The audit database does not match the API workload")
    return result


def signed(order, secret):
    payload = {"id": "evt_" + uuid4().hex, "type": "payment.succeeded",
               "data": {"order_id": order["id"], "amount": order["total"]}}
    body = json.dumps(payload, separators=(",", ":")).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return dict(content=body, headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"})


async def run(args):
    secret = os.environ["PAYMENT_WEBHOOK_SECRET"]
    rng = random.Random(args.seed)
    errors, counts = Counter(), Counter()
    created, seen, delivered = set(), set(), set()
    arrivals = []
    decisions = random.Random(args.seed + 1)
    limit = asyncio.Semaphore(32)
    poll_limit = asyncio.Semaphore(6)
    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/"), timeout=30, trust_env=False) as client:
        async def request(method, path, actor=None, **kwargs):
            if actor:
                kwargs.setdefault("headers", {})["Authorization"] = "Bearer " + actor["token"]
            try:
                async with limit:
                    response = await client.request(method, path, **kwargs)
                if response.is_success:
                    return response.json()
                code = response.json().get("error", {}).get("code", "UNKNOWN")
                errors[f"{response.status_code} {code}"] += 1
            except (httpx.HTTPError, ValueError) as exc:
                errors[type(exc).__name__] += 1
            return None

        actors = await request("POST", "/api/eval/actors", json={
            "riders": args.riders, "restaurants": args.restaurants, "customers": args.customers,
            "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": args.capacity,
        })
        if not actors:
            raise SystemExit(f"Enable evaluation actors in an isolated stack. Errors {dict(errors)}")
        riders, rests, customers = (actors[key] for key in ("riders", "restaurants", "customers"))
        menus = await asyncio.gather(*(request("GET", f"/api/restaurants/{r['id']}/menu") for r in rests))
        if not all(menus):
            raise SystemExit("Missing restaurant menus")
        positions = [[12.9716 + rng.uniform(-.015, .015), 77.5946 + rng.uniform(-.015, .015)] for _ in riders]
        offline = set(rng.sample(range(len(riders)), round(args.offline_percent * len(riders) / 100)))
        start = time.monotonic()
        deadline = start + args.duration + args.drain
        stop = asyncio.Event()

        async def ping(i):
            lat, lng = positions[i]
            positions[i] = [lat + rng.uniform(-.0002, .0002), lng + rng.uniform(-.0002, .0002)]
            rider = riders[i]
            if await request("POST", f"/api/riders/{rider['id']}/location", rider, json={"lat": lat, "lng": lng}):
                counts["gps_updates"] += 1

        async def pause(seconds):
            try:
                await asyncio.wait_for(stop.wait(), timeout=seconds)
            except asyncio.TimeoutError:
                pass

        async def move():
            next_ping = start + args.location_interval
            while not stop.is_set():
                await pause(max(0, next_ping - time.monotonic()))
                if not stop.is_set():
                    next_ping = time.monotonic() + args.location_interval
                    await asyncio.gather(*(ping(i) for i in range(len(riders)) if i not in offline))

        async def status(oid, actor, value):
            return await request("POST", f"/api/orders/{oid}/status", actor, json={"status": value})

        async def create(i):
            idx = i % len(rests)
            rest = rests[idx]
            scheduled = 0 if args.burst else i * args.duration / args.orders
            await asyncio.sleep(max(0, start + scheduled - time.monotonic()))
            actual = time.monotonic() - start
            arrivals.append((scheduled, actual))
            order = await request("POST", "/api/orders", customers[i % len(customers)],
                                  headers={"Idempotency-Key": uuid4().hex}, json={
                                      "restaurant_id": rest["id"],
                                      "items": [{"menu_item_id": menus[idx][0]["id"], "quantity": 1}],
                                      "delivery_location": {"lat": 12.9716, "lng": 77.5946},
                                  })
            if not order:
                return
            oid = order["id"]
            created.add(oid)
            payment = await request("POST", "/api/payments/webhook", **signed(order, secret))
            if payment and payment["payment_status"] == "SUCCEEDED" and await status(oid, rest, "ACCEPTED"):
                await status(oid, rest, "READY")

        async def respond(rider, offer):
            oid, fid = offer["order_id"], offer["offer_id"]
            if stop.is_set() or fid in seen or oid not in created:
                return
            seen.add(fid)
            roll = decisions.random()
            path = f"/api/riders/{rider['id']}/offers/{fid}"
            if roll < args.acceptance_rate:
                if await request("POST", path + "/accept", rider) and await status(oid, rider, "PICKED_UP"):
                    await pause(args.delivery_seconds)
                    if not stop.is_set() and await status(oid, rider, "DELIVERED"):
                        delivered.add(oid)
                        if len(delivered) == args.orders:
                            stop.set()
            elif roll < args.acceptance_rate + args.rejection_rate:
                await request("POST", path + "/reject", rider)
            else:
                counts["ignored"] += 1

        responses = []

        async def poll(rider):
            while not stop.is_set():
                async with poll_limit:
                    if stop.is_set():
                        return
                    body = await request("GET", f"/api/riders/{rider['id']}/offers", rider)
                for offer in (body or {}).get("offers", []):
                    if offer["offer_id"] not in seen:
                        responses.append(asyncio.create_task(respond(rider, offer)))
                await pause(1.5 if len(created) == args.orders else 2)

        async def produce():
            remaining = iter(range(args.orders))

            async def producer():
                for index in remaining:
                    if stop.is_set():
                        return
                    await create(index)

            await asyncio.gather(*(producer() for _ in range(min(args.orders, 18))))

        await asyncio.gather(*(ping(i) for i in range(len(riders))))
        start = time.monotonic()
        deadline = start + args.duration + args.drain
        tasks = [asyncio.create_task(fn()) for fn in (move, produce)]
        tasks += [asyncio.create_task(poll(rider)) for i, rider in enumerate(riders) if i not in offline]
        await pause(max(0, deadline - time.monotonic()))
        stop.set()
        await asyncio.gather(*tasks)
        await asyncio.gather(*responses)
    elapsed = time.monotonic() - start
    result = audit(created, [r["id"] for r in riders])
    span = max(x[1] for x in arrivals)
    result.update(attempted=len(arrivals), generation_seconds=round(span, 3),
                  arrival_rate=round((len(arrivals)-1)/max(.001,span), 3),
                  max_lag_ms=round(1000*max(b-a for a,b in arrivals), 2),
                  completion_seconds=round(elapsed-span, 3), rate_limited=sum(n for k,n in errors.items() if k.startswith("429")))
    if args.arrivals:
        with open(args.arrivals, "w", encoding="utf8") as stream:
            json.dump(arrivals, stream)
    result.update(elapsed_seconds=round(elapsed, 2), simulated_delivery_seconds=args.delivery_seconds,
                  riders=len(riders), unexpected_http_errors=sum(errors.values()), errors=dict(errors), **counts)
    print(json.dumps(result, indent=2))
    if errors or result["delivered"] != args.orders or result["ready"] != args.orders or any(result[key] for key in
            ("duplicate_assignments", "assignment_mismatches", "capacity_violations", "outside_fleet")):
        raise SystemExit(1)


def main():
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in dict(riders=100, restaurants=10, customers=300, orders=300, capacity=2, duration=120).items():
        parser.add_argument("--" + name, type=int, default=default)
    parser.add_argument("--location-interval", type=float, default=5)
    parser.add_argument("--delivery-seconds", type=float, default=2, help="Accelerated simulated pickup-to-delivery time")
    parser.add_argument("--acceptance-rate", type=float, default=.85)
    parser.add_argument("--rejection-rate", type=float, default=.10)
    parser.add_argument("--offline-percent", type=float, default=0)
    parser.add_argument("--base-url", default=os.getenv("SIMULATOR_BASE_URL", "http://localhost:8000"))
    parser.add_argument("--burst", action="store_true")
    parser.add_argument("--arrivals", help="JSON scheduled and actual monotonic offsets")
    parser.add_argument("--drain", type=float, default=90)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if (min(args.riders, args.restaurants, args.customers, args.orders, args.capacity, args.duration,
            args.location_interval) <= 0 or args.delivery_seconds < 0 or not 0 <= args.offline_percent <= 100
            or min(args.acceptance_rate, args.rejection_rate) < 0 or args.acceptance_rate + args.rejection_rate > 1):
        parser.error("Invalid count, timing or probability")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
