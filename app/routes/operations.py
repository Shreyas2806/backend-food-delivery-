from collections import Counter
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.dependencies import require_roles
from app.database import get_db
from app.models import UserRole
from app.schemas.delay import DelayPage, DelaySummary, Reason, Severity
from app.services.support_data import active_delays

router = APIRouter(prefix="/api/admin/delays", tags=["Operations Monitoring"],
                   dependencies=[Depends(require_roles(UserRole.ADMIN))],
                   responses={401: {"description": "Invalid bearer token"}, 403: {"description": "Admin only"},
                              503: {"description": "Order data unavailable"}})


@router.get("", response_model=DelayPage)
def delayed_orders(reason: Reason | None = None, severity: Severity | None = None,
                   restaurant_id: UUID | None = None, page: int = Query(1, ge=1),
                   page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    """ADMIN bearer token required. Defaults to confirmed active SLA overruns.

    Explicit reason or severity filters also allow inspection of non-breaches and unknown timing.
    Classification runs before pagination and never calls a language model.
    """
    total, orders = 0, []
    offset = (page - 1) * page_size
    for row in active_delays(db, restaurant_id):
        if not (reason or severity) and not row.delay_detected:
            continue
        if (reason and row.delay_reason != reason) or (severity and row.severity != severity):
            continue
        if offset <= total < offset + page_size:
            orders.append(row)
        total += 1
    return DelayPage(total=total, page=page, page_size=page_size, orders=orders)


@router.get("/summary", response_model=DelaySummary)
def summary(restaurant_id: UUID | None = None, db: Session = Depends(get_db)):
    """ADMIN only. Count all active orders and group confirmed overruns by primary reason."""
    total = unknown = 0
    reasons = Counter()
    for row in active_delays(db, restaurant_id):
        total += 1
        if row.delay_detected:
            reasons[row.delay_reason] += 1
        elif row.delay_detected is None:
            unknown += 1
    late = reasons.total()
    return DelaySummary(total_active_orders=total, total_delayed_orders=late, breakdown=reasons,
                        unknown_timing_orders=unknown, delay_percentage=round(100 * late / total, 2) if total else 0)
