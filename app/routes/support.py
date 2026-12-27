from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.core.dependencies import bearer_scheme
from app.schemas.support import SupportRequest, SupportResponse
from app.services.support_service import ask

router = APIRouter(prefix="/api/support", tags=["AI Customer Support"])


@router.post("/ask", response_model=SupportResponse, responses={
    401: {"description": "Missing, expired or invalid bearer token"},
    403: {"description": "Customer role and ownership required"},
    404: {"description": "Order not found"},
    422: {"description": "Invalid question or order UUID"},
    503: {"description": "Support or verified order data unavailable"},
})
async def support(body: SupportRequest, request: Request,
                  credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)):
    """Ask about your own order with a CUSTOMER bearer token.

    Try "Where is my food?", "Is my payment successful?", "Why is my delivery delayed?"
    or ask about restaurant preparation, rider presence, ETA, cancellation or history.
    Read-only tools verify current status and relevant facts. Missing or stale GPS yields
    no live estimate. LLM_TOOLS means a validated layout, DETERMINISTIC_FALLBACK uses
    the same verified facts without a model, UNSUPPORTED safely declines other requests.
    No account changes, refunds or cancellations are performed.
    """
    return await ask(credentials, body, getattr(request.app.state, "llm", None))
