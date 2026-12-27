"""One synthetic household per user with separate authenticated role sessions."""
import os
import random
from uuid import uuid4

from locust import HttpUser, between, task
from scripts.simulate_dispatch import signed


class Journey(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        # Spread kitchens across a grid to reduce competition between virtual households.
        actors = self.client.post("/api/eval/actors", json=dict(
            customers=1, restaurants=1, riders=1, rider_capacity=2,
            near=dict(lat=random.uniform(10, 20), lng=random.uniform(70, 80))), timeout=15).json()
        self.customer, self.owner, self.rider = [actors[k][0] for k in ("customers", "restaurants", "riders")]
        self.shop = "/api/restaurants/" + self.owner["id"]
        self.delivery = "/api/riders/" + self.rider["id"]
        self.menu = self.client.get(self.shop + "/menu", name="menu").json()[0]["id"]
        rest = self.request(self.owner, "GET", "/api/restaurants/me", "kitchen")
        self.point = dict(lat=rest["latitude"], lng=rest["longitude"])
        self.order = None
        self.assigned = []

    def request(self, actor, method, url, label, **kwargs):
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = "Bearer " + actor["token"]
        response = self.client.request(method, url, headers=headers, name=label, timeout=15, **kwargs)
        response.raise_for_status()
        return response.json()

    @task
    def journey(self):
        self.request(self.rider, "POST", self.delivery + "/location", "gps", json=self.point)
        if not self.order:
            self.order = self.request(self.customer, "POST", "/api/orders", "create",
                headers={"Idempotency-Key": uuid4().hex}, json=dict(restaurant_id=self.owner["id"],
                items=[dict(menu_item_id=self.menu, quantity=1)], delivery_location=self.point))["id"]
        path = "/api/orders/" + self.order
        order = self.request(self.customer, "GET", path, "owned")
        if order["payment_status"] == "PENDING":
            payment = signed(order, os.environ["PAYMENT_WEBHOOK_SECRET"])
            self.client.post("/api/payments/webhook", timeout=15, headers=payment["headers"],
                             data=payment["content"]).raise_for_status()
        self.request(self.owner, "GET", self.shop + "/orders", "restaurant orders")
        if order["status"] in ("PLACED", "ACCEPTED"):
            target = "ACCEPTED" if order["status"] == "PLACED" else "READY"
            self.request(self.owner, "POST", path + "/status", target, json={"status": target})
        if order["status"] == "DELIVERED":
            self.order = None
        else:
            self.request(self.customer, "POST", "/api/support/ask", "support",
                         json=dict(order_id=self.order, question="Where is my order?"))
            with self.client.get(path + "/track", name="track", stream=True, timeout=10,
                                 headers={"Authorization": "Bearer " + self.customer["token"]}) as stream:
                next(stream.iter_lines(chunk_size=1))
        for offer in self.request(self.rider, "GET", self.delivery + "/offers", "offers")["offers"]:
            self.request(self.rider, "POST", self.delivery + "/offers/" + offer["offer_id"] + "/accept", "accept")
            self.assigned.append(offer["order_id"])
        for oid in self.assigned[:]:
            for status in ("PICKED_UP", "DELIVERED"):
                self.request(self.rider, "POST", "/api/orders/" + oid + "/status", status, json={"status": status})
            self.assigned.remove(oid)
