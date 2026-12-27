import socket
import subprocess
import sys
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.cli import bootstrap_admin
from app.core.config import Settings, settings
from app.core.redis import get_redis_client, rider_online_key
from app.database import SessionLocal
from app.models import Order, OrderStatus, Rider, User
from app.services.dispatch_locks import db_now
from app.services.invariant_service import verify_invariants
from dispatch_support import seed, dispatch, respond, expire, deliver, race, online
from test_payments import _create_test_order, _sign_and_send
from tracking_support import server, auth
from test_support import ask, change


def test_model_selection_and_production():
    assert Settings(llm_model="<your-model>", nvidia_model="test/fallback").llm_model == "test/fallback"
    assert Settings(llm_model="primary", nvidia_model="other").llm_model == "primary"
    with pytest.raises(ValidationError):
        Settings(environment="production", enable_eval_endpoints=False)


def test_admin_bootstrap_race():
    email = f"{uuid4()}@example.com"

    def create():
        try:
            bootstrap_admin("Operator", email, uuid4().hex)
            return True
        except SystemExit:
            return False
    assert sum(race(create, create)) == 1
    with SessionLocal() as db:
        assert db.scalars(select(User).where(User.email == email)).one().role == "ADMIN"


def test_negative_notification_cannot_undo_success(client):
    oid, token = _create_test_order(client, Decimal("250.00"), 2)
    payload = dict(id=uuid4().hex, type="payment.failed", data=dict(order_id=oid, amount=500))
    for _ in range(2):
        assert _sign_and_send(client, payload).status_code == 400
    outcomes = race(lambda: _sign_and_send(client, payload).status_code,
                    lambda: _sign_and_send(client, dict(payload, id=uuid4().hex, type="payment.succeeded")).status_code)
    assert sorted(outcomes) == [200, 400]
    assert _sign_and_send(client, payload).status_code == 400
    assert client.get(f"/api/orders/{oid}", headers={"Authorization": f"Bearer {token}"}).json()["payment_status"] == "SUCCEEDED"


def test_reassigned_and_historical_counts(client):
    case = seed(distances=(.001,.002))
    from app.models import OrderStatusHistory
    with SessionLocal() as db:
        previous = None
        for index, status in enumerate(("PLACED", "ACCEPTED", "READY")):
            db.add(OrderStatusHistory(order_id=case.order.id, previous_status=previous, new_status=status,
                    changed_by=case.order.customer_id, changed_at=db_now(db)-timedelta(minutes=4-index)))
            previous = status
        db.commit()
    first = dispatch(case.order)
    expire(first)
    dispatch(case.order)
    second = dispatch(case.order)
    assert respond(client, case.riders[1], second).is_success
    with SessionLocal() as db:
        assert not any(verify_invariants(db).values())
        db.get(Rider, case.riders[1].id).active_orders = 0
        db.flush()
        assert verify_invariants(db)["rider_active_count_mismatch"] == 1
        db.rollback()
    for status in ("PICKED_UP", "DELIVERED"):
        assert deliver(client, case.riders[1], case.order, status).is_success
    with SessionLocal() as db:
        assert not any(verify_invariants(db).values())


@pytest.mark.parametrize("compatible", [True, False])
def test_batch_changes_actual_offer(client, monkeypatch, compatible):
    monkeypatch.setattr(settings, "enable_order_batching", True)
    case = seed(count=2, distances=(.002,.001))
    for o in case.orders:
        change(o, delivery_latitude=13.01)
    if not compatible:
        change(case.orders[1], delivery_latitude=13.1)
    redis = get_redis_client()
    redis.delete(rider_online_key(case.riders[1].id))
    first = dispatch(case.order)
    online(case.riders[1].id)
    second = dispatch(case.orders[1])
    assert second.rider_id == case.riders[0 if compatible else 1].id
    result = race(lambda: respond(client, case.rider, first),
                  lambda: respond(client, case.riders[0 if compatible else 1], second))
    assert all(r.is_success for r in result)
    with SessionLocal() as db:
        assert not any(verify_invariants(db).values())
        from app.services.dispatch_ranking import active_routes
        routes = active_routes(db, [case.rider.id])
        assert bool(routes) == compatible
        if compatible:
            assert len(routes[case.order.id]) == 3 and len(routes[case.orders[1].id]) == 4


def test_surge_protects_neighbor(client, monkeypatch):
    monkeypatch.setattr(settings, "enable_surge_aware_dispatch", True)
    case = seed(count=4, distances=(-.001, .002))
    from app.models import Restaurant
    with SessionLocal() as db:
        db.get(Restaurant, case.restaurant.id).latitude = 13.00001
        db.commit()
    # Local supply near the zone edge wins when the current zone is under pressure.
    assert dispatch(case.order).rider_id == case.riders[1].id


@contextmanager
def independent_api():
    from dispatch_support import wait_for
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        child = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--fd", str(sock.fileno()),
                                  "--log-level", "error"], pass_fds=(sock.fileno(),))
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=12) as http:
                def ready():
                    try:
                        return http.get("/health").is_success
                    except httpx.TransportError:
                        return False
                wait_for(ready, timeout=25)
                yield http
        finally:
            child.terminate()
            child.wait(timeout=15)


def test_real_shared_quota(monkeypatch):
    monkeypatch.setattr(settings, "enable_distributed_rate_limiting", True)
    monkeypatch.setattr(settings, "rate_limit_general_per_minute", 100)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 12)
    case = seed()
    monkeypatch.setenv("ENABLE_DISTRIBUTED_RATE_LIMITING", "true")
    monkeypatch.setenv("RATE_LIMIT_GENERAL_PER_MINUTE", "100")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "12")
    with server() as left, independent_api() as right:
        def read(i):
            return (left if i % 2 else right).get(f"/api/orders/{case.order.id}", headers=auth(case.order), timeout=15)
        with ThreadPoolExecutor(24) as pool:
            replies = list(pool.map(read, range(200)))
        assert sum(r.status_code == 200 for r in replies) == 100
        assert sum(r.status_code == 429 and "Retry-After" in r.headers for r in replies) == 100
        from dispatch_support import headers
        assert left.get("/api/auth/me", headers=headers(case.owner)).is_success
        import time
        time.sleep(12.1)
        assert read(0).is_success


@pytest.mark.parametrize("mode", ["timeout", "offline", "malformed", "valid"])
def test_provider_failures(client, mode, monkeypatch):
    from types import SimpleNamespace as NS
    from app.main import app
    case = seed()

    async def completion(messages, **kwargs):
        if mode == "timeout":
            raise TimeoutError()
        if mode == "offline":
            raise ConnectionError()
        if len(messages) == 2:
            msg = NS(tool_calls=[NS(type="function", id="x", function=NS(name="get_order_status", arguments="{}"))])
        else:
            msg = NS(tool_calls=[], content="bad" if mode == "malformed" else
                     '{"intent":"ORDER_STATUS","status":"READY","style":"STATUS_FIRST","include_distance":false}')
        return NS(usage=None, choices=[NS(message=msg, finish_reason="stop")])

    with monkeypatch.context() as patch:
        patch.setattr(app.state, "llm", NS(chat=NS(completions=NS(create=completion))))
        result = ask(client, case.order).json()
        assert result["grounded"] and result["status"] == "READY"
        assert result["response_source"] == ("LLM_TOOLS" if mode == "valid" else "DETERMINISTIC_FALLBACK")
        assert ask(client, case.order, order_id=str(uuid4())).status_code == 404
