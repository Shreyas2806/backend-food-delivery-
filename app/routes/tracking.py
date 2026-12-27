from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.core.dependencies import bearer_scheme, token_claims
from app.realtime.sse import TrackingResponse
from app.services.tracking_service import Access, stream_order_tracking

router = APIRouter(tags=["Tracking"])


@router.get(
    "/api/orders/{order_id}/track",
    response_class=TrackingResponse,
    summary="Stream customer order tracking over SSE",
    description=(
        "Send the customer or admin bearer JWT in Authorization. The owning customer and admins can "
        "read this order. Each connection starts with a fresh snapshot, including after Last-Event-ID. "
        "No historical replay. Events include order_status, rider_assigned, location_update and eta_update. "
        "JSON includes order_id, status, timestamp, location {lat, lng}, distance_km and eta_minutes. "
        "ETA includes pickup until PICKED_UP and is unavailable for stale GPS. Silence for 60 seconds "
        "triggers rider_offline. Heartbeat comments keep idle connections open. Stop reconnecting "
        "after delivered, cancelled or a terminal snapshot. Use curl.exe -N or a streaming HTTP client."
    ),
    responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"},
              "example": 'event: order_status\ndata: {"order_id":"00000000-0000-0000-0000-000000000001",'
                         '"status":"READY","timestamp":"2026-12-27T10:00:00Z"}\n\n'}}},
        401: {"description": "Invalid, missing or expired bearer token"},
        403: {"description": "Insufficient permissions or wrong customer"},
        404: {"description": "Order not found"},
        503: {"description": "Order state temporarily unavailable"},
    },
)
async def track_order(
    order_id: UUID,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    last_event_id: str | None = Header(None, alias="Last-Event-ID", description="Reconnect with a fresh snapshot"),
):
    claims = token_claims(credentials)
    access = Access(order_id, UUID(claims["sub"]), claims["role"], float(claims["exp"]))
    reader = request.app.state.tracking_reader
    order = await reader.read(access)
    return TrackingResponse(
        stream_order_tracking(request.app.state.tracking_hub, reader, access, order),
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
