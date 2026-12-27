"""Run one order on a development HTTP stack. Requires evaluation actors and dispatch workers."""
import argparse
import asyncio
import json
import os
import time
from uuid import uuid4

import httpx
from dotenv import load_dotenv

if __package__:
    from .simulate_tracking import api, signed, transition
else:
    from simulate_tracking import api, signed, transition


async def demonstrate(http, job, stage, question):
    order = await api(http, f"/api/orders/{job['id']}", job["customer"], method="GET")
    before = time.perf_counter()
    response = await api(http, "/api/support/ask", job["customer"], json={"order_id": job["id"], "question": question})
    elapsed = (time.perf_counter() - before) * 1000
    print(json.dumps(dict(verified_status=order["status"], latency_ms=round(elapsed, 2),
                          **{key: response[key] for key in ("question", "intent", "tools_used", "answer",
                                                           "response_source", "grounded")})), flush=True)
    if response["status"] != order["status"] or response["payment_status"] != order["payment_status"] or not response["grounded"]:
        raise RuntimeError("Support and the order API disagree")


async def workflow(http, scenario="delivered", check=demonstrate):
    actors = await api(http, "/api/eval/actors", json={
        "customers": 2, "restaurants": 1, "riders": 1, "near": {"lat": 12.97, "lng": 77.59}, "rider_capacity": 1})
    owner, rider = actors["restaurants"][0], actors["riders"][0]
    customer, other = actors["customers"]
    restaurant = await api(http, "/api/restaurants/me", owner, method="GET")
    lat, lng = restaurant["latitude"], restaurant["longitude"]
    location = f"/api/riders/{rider['id']}/location"
    await api(http, location, rider, json={"lat": lat, "lng": lng})
    last_ping = time.monotonic()
    menu = await api(http, f"/api/restaurants/{owner['id']}/menu", method="GET")
    order = await api(http, "/api/orders", customer, headers={"Idempotency-Key": uuid4().hex}, json={
        "restaurant_id": owner["id"], "items": [{"menu_item_id": menu[0]["id"], "quantity": 1}],
        "delivery_location": {"lat": lat + .006, "lng": lng + .002}})
    job = dict(id=order["id"], owner=owner, rider=rider, customer=customer, other=other)
    await check(http, job, "pending", "Where is my order?")
    if scenario == "payment-pending":
        return await check(http, job, "pending", "Why is my order delayed?")
    payment = await api(http, "/api/payments/webhook", **signed(order, os.environ["PAYMENT_WEBHOOK_SECRET"]))
    if payment["payment_status"] != "SUCCEEDED":
        raise RuntimeError("Payment was not confirmed")
    await check(http, job, "paid", "Is my payment successful?")
    await transition(http, job, "ACCEPTED")
    await check(http, job, "accepted", "Is my food being prepared?")
    await transition(http, job, "READY")
    await check(http, job, "ready", "Has a rider been assigned?")
    path = f"/api/riders/{rider['id']}/offers"
    async with asyncio.timeout(45):
        while True:
            offers = (await api(http, path, rider, method="GET"))["offers"]
            offer = next((item for item in offers if item["order_id"] == job["id"]), None)
            if offer:
                break
            await asyncio.sleep(.4)
    if scenario == "offer-timeout":
        async with asyncio.timeout(int(os.getenv("DISPATCH_OFFER_TIMEOUT_SECONDS", "30")) + 20):
            while offer in (await api(http, path, rider, method="GET"))["offers"]:
                await asyncio.sleep(1)
        return await check(http, job, "timeout", "Why is my order delayed?")
    await api(http, path + "/" + offer["offer_id"] + "/accept", rider)
    await check(http, job, "assigned", "Where is my delivery partner?")
    await transition(http, job, "PICKED_UP")
    interval = int(os.getenv("RIDER_LOCATION_UPDATE_INTERVAL_SECONDS", "5"))
    await asyncio.sleep(max(0, interval + .2 - (time.monotonic() - last_ping)))
    await api(http, location, rider, json={"lat": lat + .002, "lng": lng})
    await check(http, job, "picked_up", "When will my food arrive?")
    if scenario == "rider-offline":
        await asyncio.sleep(int(os.getenv("RIDER_LOCATION_TTL_SECONDS", "60")) + 2)
        await check(http, job, "offline", "Is my rider offline?")
        await api(http, location, rider, json={"lat": lat + .005, "lng": lng})
    await transition(http, job, "DELIVERED")
    await check(http, job, "delivered", "Where is my order?")


async def run(base_url, scenario):
    async with httpx.AsyncClient(base_url=base_url, timeout=45, trust_env=False) as http:
        await workflow(http, scenario)


if __name__ == "__main__":
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--scenario", default="delivered",
                        choices=["payment-pending", "rider-offline", "offer-timeout", "delivered"])
    options = parser.parse_args()
    asyncio.run(run(options.base_url, options.scenario))
