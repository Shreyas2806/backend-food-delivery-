"""Real AMQP, real Celery worker processes and no eager mode."""
import subprocess
import sys
from contextlib import contextmanager
from datetime import timedelta

import pytest

from app.core.celery_app import celery_app
from app.database import SessionLocal
from app.models import DeliveryOffer, DispatchOutbox, OfferStatus, OrderStatus, OutboxStatus
from app.workers.dispatch_worker import dispatch_order
from app.workers.outbox_worker import publish_pending_outbox_events
from dispatch_support import assert_consistent, deliver, headers, pending, respond, seed, wait_for

CELERY = ["celery", "-A", "app.core.celery_app.celery_app"]
WORKER = CELERY + ["worker", "--without-gossip", "--without-mingle", "-c", "2",
                   "-Q", "dispatch,offer_expiration,dispatch_recovery", "-l", "WARNING"]


@pytest.fixture(autouse=True)
def clean_broker(test_database):
    assert not celery_app.conf.task_always_eager and celery_app.connection().hostname == "test-rabbitmq"
    with celery_app.connection_for_write() as connection:
        for q in celery_app.conf.task_queues:
            queue = q(connection.default_channel)
            queue.declare()
            queue.purge()


@contextmanager
def processes(*commands):
    running = []
    try:
        for command in commands:
            running.append(subprocess.Popen(command, stdout=subprocess.DEVNULL))
        yield
    finally:
        for proc in reversed(running):
            proc.terminate()
        for proc in running:
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def test_real_30s_timeout_and_redispatch(client):
    case = seed(distances=(.001, .002), status=OrderStatus.ACCEPTED)
    beat = CELERY + ["beat", "--schedule=/tmp/test-beat", "-l", "WARNING"]
    with processes(WORKER, beat, [sys.executable, "-m", "app.workers.outbox_worker"]):
        assert deliver(client, case.owner, case.order, "READY").is_success
        first = wait_for(lambda: pending(case.order), timeout=20)
        assert first.rider_id == case.rider.id
        assert first.expires_at - first.offered_at == timedelta(seconds=30)
        path = f"/api/riders/{case.rider.id}/offers"
        assert client.get(path, headers=headers(case.rider)).json()["offers"][0]["offer_id"] == str(first.id)

        def next_offer():
            row = pending(case.order)
            return row if row and row.id != first.id else None

        second = wait_for(next_offer, timeout=45)
        assert second.rider_id == case.riders[1].id and second.offered_at >= first.expires_at
        assert respond(client, case.rider, first).json()["error"]["code"] == "OFFER_EXPIRED"
        assert respond(client, case.riders[1], second).is_success
        assert client.get(f"/api/riders/{second.rider_id}/offers", headers=headers(case.riders[1])).json() == {"offers": []}
        with SessionLocal() as db:
            assert db.get(DeliveryOffer, first.id).status == OfferStatus.EXPIRED
            assert db.query(DispatchOutbox).filter_by(status=OutboxStatus.PUBLISHED).count() == 2
        assert_consistent()


def test_waiting_order_automatically_uses_released_capacity(client):
    case = seed(count=2, capacity=1, status=OrderStatus.ACCEPTED)
    with processes(WORKER, [sys.executable, "-m", "app.workers.outbox_worker"]):
        assert deliver(client, case.owner, case.order, "READY").is_success
        first = wait_for(lambda: pending(case.order), timeout=20)
        assert respond(client, case.rider, first).is_success
        other = case.orders[1]
        assert deliver(client, case.owner, other, "READY").is_success

        def scheduled():
            with SessionLocal() as db:
                return db.query(DispatchOutbox).filter_by(aggregate_id=other.id, event_type="ORDER_RETRY").first()

        assert wait_for(scheduled) and not pending(other)
        assert deliver(client, case.rider, case.order, "PICKED_UP").is_success
        assert deliver(client, case.rider, case.order, "DELIVERED").is_success
        assert wait_for(lambda: pending(other), timeout=18).rider_id == case.rider.id
        assert_consistent()


def test_invalid_message_dead_letter():
    with processes(WORKER), celery_app.connection_for_write() as connection:
        result = dispatch_order.delay("not-a-uuid")
        queue = celery_app.amqp.queues["dispatch.dlq"](connection.default_channel)
        message = wait_for(lambda: queue.get(no_ack=False), timeout=20)
        assert message.headers["id"] == result.id
        message.ack()


@pytest.mark.parametrize("signal", ["before_commit", "after_commit"])
def test_real_worker_crash_redelivery_and_duplicate(client, signal):
    case = seed(status=OrderStatus.ACCEPTED)
    assert deliver(client, case.owner, case.order, "READY").is_success
    assert publish_pending_outbox_events() == 1
    # Exit abruptly in a separate test-only solo worker with an unacknowledged message.
    script = f"""
import os
from sqlalchemy import event
from app.database import SessionLocal
from app.core.celery_app import celery_app
event.listen(SessionLocal, '{signal}', lambda session: os._exit(73))
celery_app.worker_main(['worker', '-P', 'solo', '--without-gossip', '--without-mingle', '-Q', 'dispatch'])
"""
    proc = subprocess.run([sys.executable, "-c", script], timeout=25, stdout=subprocess.DEVNULL)
    assert proc.returncode == 73
    assert bool(pending(case.order)) == (signal == "after_commit")
    with processes(WORKER):
        wait_for(lambda: pending(case.order), timeout=20)
        dispatch_order.delay(str(case.order.id))
        # Wait for consumption, then allow a warm worker shutdown to finish pending tasks.
        with celery_app.connection_for_write() as connection:
            def drained():
                return connection.default_channel.queue_declare(queue="dispatch", passive=True).message_count == 0
            wait_for(drained, timeout=20)
    with SessionLocal() as db:
        assert db.query(DeliveryOffer).count() == 1
    assert_consistent()
