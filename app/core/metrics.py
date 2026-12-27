"""Emit structured events to stdout for aggregation across API and Celery processes."""
import json
import logging
from time import perf_counter
from uuid import uuid4


def metric(event, **fields):
    logging.getLogger("tomato.metrics").info(json.dumps({"event": event, **fields}))


class RequestMetrics:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started, status, request_id = perf_counter(), 500, uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def wrapped(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"].append((b"x-request-id", request_id.encode()))
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            metric("http", request_id=request_id, route=getattr(scope.get("route"), "path", "unmatched"),
                   status=status, error=int(status >= 500), rate_limited=int(status == 429),
                   duration_ms=round((perf_counter()-started)*1000, 2),
                   active_sse=len(scope["app"].state.tracking_hub.clients) if hasattr(scope["app"].state, "tracking_hub") else 0)
