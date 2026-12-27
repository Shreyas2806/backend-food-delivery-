import asyncio

from fastapi.responses import StreamingResponse

from app.core.config import settings


def format_sse_event(name, snapshot, *, retry=False):
    data = snapshot.model_dump_json()
    prefix = f"retry: {settings.tracking_reconnect_milliseconds}\n" if retry else ""
    frame = f"{prefix}event: {name}\ndata: {data}\n\n".encode("utf-8")
    if len(frame) > settings.tracking_event_max_bytes:
        raise ValueError("Tracking event exceeds configured size")
    return frame


def send_heartbeat():
    return b": heartbeat\n\n"


class TrackingResponse(StreamingResponse):
    media_type = "text/event-stream"

    async def stream_response(self, send):
        async def bounded_send(message):
            async with asyncio.timeout(settings.tracking_send_timeout_seconds):
                await send(message)
        try:
            await super().stream_response(bounded_send)
        except TimeoutError:
            # A blocked client can reconnect to a new authoritative snapshot.
            return
        finally:
            await self.body_iterator.aclose()
