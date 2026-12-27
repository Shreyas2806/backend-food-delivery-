from datetime import datetime, timezone
from uuid import uuid4

import jwt

from app.core.config import settings
from app.database import SessionLocal
from app.models import User, UserRole
from dispatch_support import headers, seed
from tracking_support import auth, events, server, track, until


def test_access():
    case = seed()
    with SessionLocal() as db:
        other = User(name="Another", email=f"{uuid4()}@example.com", role=UserRole.CUSTOMER)
        admin = User(name="Admin", email=f"{uuid4()}@example.com", role=UserRole.ADMIN)
        db.add_all([other, admin])
        db.commit()
    with server() as http:
        for token, code in [({}, 401), ({"Authorization": "Bearer bad"}, 401),
                            (headers(other), 403), (headers(case.rider), 403), (headers(case.owner), 403)]:
            with track(http, case.order, token) as result:
                assert result.status_code == code
        with track(http, case.order, headers(admin)) as response:
            assert until(events(response), "snapshot")["order_id"] == str(case.order.id)
        assert http.get(f"/api/orders/{uuid4()}/track", headers=auth(case.order)).status_code == 404
        with SessionLocal() as db:
            db.get(User, case.order.customer_id).is_active = False
            db.commit()
        with track(http, case.order) as result:
            assert result.status_code == 401


def test_expiration_and_revocation(monkeypatch):
    monkeypatch.setattr(settings, "tracking_auth_recheck_seconds", .2)
    case = seed()
    with server() as http:
        now = int(datetime.now(timezone.utc).timestamp())
        token = jwt.encode(dict(sub=str(case.order.customer_id), role="CUSTOMER", iat=now, exp=now+2),
                           settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
        short = {"Authorization": "Bearer " + token}
        with track(http, case.order, short) as response:
            stream = events(response)
            until(stream, "snapshot")
            assert next(stream, None) is None
        with track(http, case.order, short) as result:
            assert result.status_code == 401
        with track(http, case.order) as response:
            stream = events(response)
            until(stream, "snapshot")
            with SessionLocal() as db:
                db.get(User, case.order.customer_id).is_active = False
                db.commit()
            assert next(stream, None) is None
