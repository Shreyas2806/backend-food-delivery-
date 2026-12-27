from datetime import timedelta

import pytest
from celery import Celery
from celery.exceptions import Reject, Retry
from redis import Redis
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import RedisUnavailableError
from app.database import SessionLocal
from app.models import DeliveryOffer, DispatchOutbox, OfferStatus, Order, OrderStatus, OutboxStatus, Rider, User
from app.services.assignment_service import accept_rider_offer
from app.services.dispatch_locks import db_now
from app.services.dispatch_service import dispatch_order_by_id
from app.services.outbox_service import (
    claim_due_outbox_events, enqueue_dispatch_outbox_event, mark_outbox_published, mark_outbox_retry,
)
from app.core.redis import get_redis_client
from app.workers import dispatch_worker, outbox_worker
from app.workers.dispatch_recovery_worker import recover_stale_dispatch, audit_capacity
from dispatch_support import assert_consistent, deliver, dispatch, headers, seed


def test_unavailable_broker_durable_ready_and_republish(client, monkeypatch):
    case = seed(status=OrderStatus.ACCEPTED)
    offline = Celery("offline", broker="amqp://127.0.0.1:1//")
    with monkeypatch.context() as patch:
        patch.setattr(outbox_worker, "celery_app", offline)
        assert deliver(client, case.owner, case.order, "READY").is_success
        assert outbox_worker.publish_pending_outbox_events() == 0
    with SessionLocal() as db:
        row = db.query(DispatchOutbox).one()
        assert row.status == OutboxStatus.PENDING and row.retry_count == 1
        assert row.next_attempt_at > row.created_at
        assert db.get(Order, case.order.id).status == OrderStatus.READY
        assert db.query(DeliveryOffer).count() == 0
        row.next_attempt_at = db_now(db)
        db.commit()
    assert outbox_worker.publish_pending_outbox_events() == 1
    with SessionLocal() as db:
        assert db.query(DispatchOutbox).one().status == OutboxStatus.PUBLISHED


def test_lease_recovery_after_confirm_and_stale_publisher():
    case = seed()
    with SessionLocal() as db:
        enqueue_dispatch_outbox_event(db, order_id=case.order.id)
        db.commit()
        first = claim_due_outbox_events(db)[0]
        old = first.processing_started_at
        dispatch_worker.dispatch_order.apply_async(args=[str(case.order.id)])
        first.lease_expires_at = db_now(db) - timedelta(seconds=1)
        db.commit()
    with SessionLocal() as db:
        new = claim_due_outbox_events(db)[0]
        assert new.id == first.id
        mark_outbox_published(db, new.id, new.processing_started_at)
    with SessionLocal() as db:
        mark_outbox_retry(db, first.id, old, "late publisher")
    with SessionLocal() as db:
        assert db.get(DispatchOutbox, first.id).status == OutboxStatus.PUBLISHED


def test_redis_down_then_recovered(monkeypatch):
    case = seed()
    offline = Redis(host="127.0.0.1", port=1, socket_connect_timeout=.1)
    with SessionLocal() as db, pytest.raises(RedisUnavailableError):
        dispatch_order_by_id(db, offline, case.order.id)
    with monkeypatch.context() as patch:
        patch.setattr(dispatch_worker, "get_redis_client", lambda: offline)
        task = dispatch_worker.dispatch_order
        for attempt, error in [(0, Retry), (5, Reject)]:
            task.push_request(retries=attempt, called_directly=False, is_eager=True, args=(str(case.order.id),))
            try:
                with pytest.raises(error):
                    task.run(str(case.order.id))
            finally:
                task.pop_request()
    assert dispatch(case.order)
    assert_consistent()


def test_recovery_skips_live_and_assigned_and_requeues_failed(client):
    case = seed(4, capacity=4)
    first = dispatch(case.orders[0])
    assert client.post(f"/api/riders/{case.rider.id}/offers/{first.id}/accept", headers=headers(case.rider)).is_success
    assert dispatch(case.orders[1])
    with SessionLocal() as db:
        enqueue_dispatch_outbox_event(db, order_id=case.orders[2].id)
        db.commit()
        claim = claim_due_outbox_events(db)[0]
        mark_outbox_retry(db, claim.id, claim.processing_started_at, "failure", max_retries=1)
        assert recover_stale_dispatch(db) == 2
        assert recover_stale_dispatch(db) == 0
        ids = set(db.scalars(select(DispatchOutbox.aggregate_id).where(DispatchOutbox.status == OutboxStatus.PENDING)))
        assert ids == {o.id for o in case.orders[2:]}
    assert_consistent()


def test_orphan_and_inconsistent_counter_reported(caplog):
    case = seed()
    offer = dispatch(case.order)
    with SessionLocal() as db:
        db.get(Order, case.order.id).status = OrderStatus.CANCELLED
        db.get(Rider, case.rider.id).active_orders = 1
        db.commit()
        assert recover_stale_dispatch(db) == 0
        assert db.get(DeliveryOffer, offer.id).status == OfferStatus.CANCELLED
        assert audit_capacity(db) == 1
        assert "CAPACITY_MISMATCH" in caplog.text
        assert db.get(Rider, case.rider.id).active_orders == 1


def test_real_database_failure_rolls_back_assignment():
    case = seed()
    offer = dispatch(case.order)
    with SessionLocal() as db:
        actor = db.get(User, case.rider.user_id)

        @event.listens_for(db, "before_commit")
        def fail_after_updates(session):
            session.flush()
            session.execute(text("UPDATE riders SET active_orders=-1 WHERE id=:id"), {"id": case.rider.id})

        with pytest.raises(IntegrityError):
            accept_rider_offer(db, get_redis_client(), case.rider.id, offer.id, actor)
        db.rollback()
    with SessionLocal() as db:
        assert db.get(DeliveryOffer, offer.id).status == OfferStatus.PENDING
        assert db.get(Order, case.order.id).rider_id is None
    assert_consistent()


def test_replay_skips_duplicate_and_assigned(client):
    from app.cli import replay_dispatch
    from dispatch_support import respond
    case = seed()
    replay_dispatch(case.order.id)
    with pytest.raises(SystemExit, match="already queued"):
        replay_dispatch(case.order.id)
    assert respond(client, case.rider, dispatch(case.order)).is_success
    with pytest.raises(SystemExit, match="unassigned"):
        replay_dispatch(case.order.id)


def test_admin_stats_and_openapi(client):
    case = seed(capacity=1)
    dispatch(case.order)
    path = "/api/admin/dispatch/stats"
    assert client.get(path, headers=headers(case.rider)).status_code == 403
    with SessionLocal() as db:
        actor = db.get(User, case.owner.id)
        actor.role = "ADMIN"
        db.commit()
        db.refresh(actor)
    stats = client.get(path, headers=headers(actor)).json()
    assert stats["pending_offers"] == 1 and stats["available_riders"] == 0
    schema = client.get("/openapi.json").json()
    assert schema["info"]["version"] == "0.8.0"
    assert path in schema["paths"]
    assert client.get("/ready").status_code == 200
    assert client.get("/health").status_code == 200
