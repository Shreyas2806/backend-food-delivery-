"""One asynchronous Pub/Sub reader per API process, with local reference counts."""
import asyncio
import logging
import random
from collections import defaultdict, deque
from contextlib import suppress
from datetime import datetime, timezone

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import order_assignment_channel, order_status_channel, rider_location_channel
from app.schemas.tracking import LocationSample, OrderNotice

logger = logging.getLogger("tomato.tracking")


class Client:
    def __init__(self, order_id):
        self.order_id = order_id
        self.rider_id = None
        self.channels = set()
        self.controls = deque(maxlen=settings.tracking_client_queue_size)
        self.latest = None
        self.wake = asyncio.Event()

    def push(self, value):
        if isinstance(value, LocationSample):
            if value.rider_id != self.rider_id or (self.latest and self.latest.timestamp >= value.timestamp):
                return
            self.latest = value
        else:
            # Control messages are invalidations. One authoritative reload can
            # replace repeated signals without ever evicting a terminal state.
            if value in ("down", "close"):
                self.latest = None
            if not self.controls or self.controls[-1] != value:
                self.controls.append(value)
        self.wake.set()

    async def receive(self, timeout):
        if not self.wake.is_set():
            try:
                await asyncio.wait_for(self.wake.wait(), timeout)
            except TimeoutError:
                return None
        if self.controls:
            result = self.controls.popleft()
        else:
            result, self.latest = self.latest, None
        if not self.controls and not self.latest:
            self.wake.clear()
        return result


class TrackingHub:
    def __init__(self):
        self.redis = Redis(
            host=settings.redis_host, port=settings.redis_port, db=settings.redis_db,
            password=(settings.redis_password or "").strip() or None,
            max_connections=settings.redis_max_connections + 1,  # One dedicated subscriber.
            socket_connect_timeout=settings.redis_connect_timeout_seconds,
            socket_timeout=settings.redis_socket_timeout_seconds,
        )
        self.clients = set()
        self.listeners = defaultdict(set)
        self.confirmed = set()
        self.changed = asyncio.Event()
        self.progress = asyncio.Event()
        self.failed = False
        self.closing = False
        self.reader = None
        self.read_slots = asyncio.Semaphore(settings.redis_max_connections)

    def _notify(self):
        self.progress.set()
        self.progress = asyncio.Event()

    def _listen(self, client, channel):
        self.listeners[channel].add(client)
        client.channels.add(channel)
        self.changed.set()

    def _leave(self, client, channel):
        self.listeners[channel].discard(client)
        if not self.listeners[channel]:
            del self.listeners[channel]
        client.channels.discard(channel)
        self.changed.set()

    def register(self, client):
        self.clients.add(client)
        self._listen(client, order_status_channel(client.order_id))
        self._listen(client, order_assignment_channel(client.order_id))
        if self.reader is None or self.reader.done():
            self.reader = asyncio.create_task(self._run(), name="tomato-tracking-redis")

    def switch_rider(self, client, rider_id):
        if client.rider_id == rider_id:
            return
        if client.rider_id:
            self._leave(client, rider_location_channel(client.rider_id))
        client.latest = None
        client.rider_id = rider_id
        if rider_id:
            self._listen(client, rider_location_channel(rider_id))

    def remove(self, client):
        for channel in list(client.channels):
            self._leave(client, channel)
        self.clients.discard(client)
        client.latest = None
        client.controls.clear()

    async def ready(self, client):
        # SUBSCRIBE is asynchronous. Wait for the server acknowledgement before
        # reading the initial snapshot so a concurrent update is buffered.
        try:
            async with asyncio.timeout(settings.redis_connect_timeout_seconds + 1):
                while not self.failed and not self.closing:
                    if client.channels <= self.confirmed:
                        return True
                    await self.progress.wait()
        except TimeoutError:
            pass
        return False

    def _route(self, channel, data):
        if not data or len(data) > settings.tracking_event_max_bytes or channel not in self.listeners:
            return
        try:
            if channel.endswith(":location_updates"):
                sample = LocationSample.model_validate_json(data)
                if (channel != rider_location_channel(sample.rider_id)
                        or sample.timestamp > datetime.now(timezone.utc)):
                    return
                signal = sample
            else:
                notice = OrderNotice.model_validate_json(data)
                if channel not in (order_status_channel(notice.order_id), order_assignment_channel(notice.order_id)):
                    return
                signal = "sync"
        except (ValueError, TypeError, OverflowError):
            return
        for client in self.listeners[channel]:
            client.push(signal)

    async def _run(self):
        delay = .25
        while not self.closing:
            if not self.listeners:
                self.changed.clear()
                await self.changed.wait()
                continue
            try:
                async with self.redis.pubsub() as sub:
                    subscribed = set()
                    loop = asyncio.get_running_loop()
                    last_ping = loop.time()
                    ping_due = ack_due = None
                    while self.listeners:
                        if self.changed.is_set() or not subscribed:
                            self.changed.clear()
                            desired = set(self.listeners)
                            if extra := subscribed - desired:
                                self.confirmed.difference_update(extra)
                                await sub.unsubscribe(*extra)
                            if missing := desired - subscribed:
                                await sub.subscribe(*missing)
                                ack_due = loop.time() + settings.redis_socket_timeout_seconds
                            subscribed = desired
                        msg = await sub.get_message(timeout=.025)
                        if msg and msg["type"] == "subscribe":
                            channel = msg["channel"].decode()
                            if channel in subscribed:
                                self.confirmed.add(channel)
                            self._notify()
                            if subscribed <= self.confirmed:
                                delay = .25
                                if self.failed:
                                    self.failed = False
                                    for client in self.clients:
                                        client.push("restored")
                        elif msg and msg["type"] == "message":
                            self._route(msg["channel"].decode(errors="replace"), msg["data"])
                        elif msg and msg["type"] == "pong":
                            ping_due = None
                        now = loop.time()
                        if (ack_due and now > ack_due and not subscribed <= self.confirmed) or (
                            ping_due and now > ping_due
                        ):
                            raise TimeoutError
                        if not ping_due and now - last_ping >= 5:
                            await sub.ping()
                            last_ping = now
                            ping_due = now + settings.redis_socket_timeout_seconds
            except (RedisError, OSError, TimeoutError):
                if not self.failed:
                    logger.warning("TRACKING_SUBSCRIPTION_UNAVAILABLE")
                    self.failed = True
                    for client in self.clients:
                        client.push("down")
                self.confirmed.clear()
                self._notify()
                await asyncio.sleep(random.uniform(.8, 1) * delay)
                delay = min(delay * 2, 15)
            finally:
                self.confirmed.clear()
                self._notify()

    async def close(self):
        self.closing = True
        for client in self.clients:
            client.push("close")
        self._notify()
        if self.reader:
            self.reader.cancel()
            with suppress(asyncio.CancelledError):
                await self.reader
        await self.redis.aclose()
