from celery import Celery
from celery.signals import task_failure, task_postrun
from app.core.metrics import metric


@task_failure.connect
def record_failure(sender=None, **kwargs):
    metric("celery_failure", task=sender.name)


@task_postrun.connect
def record_completion(sender=None, state=None, **kwargs):
    metric("celery_processed", task=sender.name, state=state)

from celery.signals import worker_process_init, celeryd_after_setup
from kombu import Exchange, Queue

from app.core.config import settings

dlx_exchange = Exchange("dispatch.dlx", type="direct", durable=True)
default_exchange = Exchange("tomato", type="direct", durable=True)

celery_app = Celery(
    "tomato",
    broker=settings.broker_url,
    include=[
        "app.workers.dispatch_worker",
        "app.workers.offer_expiration_worker",
        "app.workers.dispatch_recovery_worker",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # RabbitMQ 4.4 disallows the transient non-exclusive pidbox used by Celery 5.4.
    worker_enable_remote_control=False,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_prefetch_multiplier=settings.celery_worker_prefetch_multiplier,
    worker_concurrency=settings.celery_worker_concurrency,
    broker_connection_retry_on_startup=True,
    broker_connection_timeout=3,
    task_publish_retry_policy={"max_retries": 2},
    broker_transport_options={"confirm_publish": True},
    task_default_delivery_mode="persistent",
    task_soft_time_limit=20,
    task_time_limit=30,
    task_queues=(
        Queue(
            "dispatch",
            exchange=default_exchange,
            routing_key="dispatch",
            durable=True,
            queue_arguments={"x-dead-letter-exchange": "dispatch.dlx", "x-dead-letter-routing-key": "dispatch.dlq"},
        ),
        Queue(
            "offer_expiration",
            exchange=default_exchange,
            routing_key="offer_expiration",
            durable=True,
            queue_arguments={"x-dead-letter-exchange": "dispatch.dlx", "x-dead-letter-routing-key": "dispatch.dlq"},
        ),
        Queue(
            "dispatch_recovery",
            exchange=default_exchange,
            routing_key="dispatch_recovery",
            durable=True,
            queue_arguments={"x-dead-letter-exchange": "dispatch.dlx", "x-dead-letter-routing-key": "dispatch.dlq"},
        ),
        Queue("dispatch.dlq", exchange=dlx_exchange, routing_key="dispatch.dlq", durable=True),
    ),
    task_routes={
        "app.workers.dispatch_worker.dispatch_order": {"queue": "dispatch", "routing_key": "dispatch"},
        "app.workers.offer_expiration_worker.expire_offers_task": {
            "queue": "offer_expiration",
            "routing_key": "offer_expiration",
        },
        "app.workers.dispatch_recovery_worker.recover_dispatch_task": {
            "queue": "dispatch_recovery",
            "routing_key": "dispatch_recovery",
        },
    },
    beat_schedule={
        "expire-pending-offers": {
            "task": "app.workers.offer_expiration_worker.expire_offers_task",
            "schedule": float(settings.offer_expiration_check_interval_seconds),
            "options": {"expires": 2 * settings.offer_expiration_check_interval_seconds},
        },
        "recover-stale-dispatch": {
            "task": "app.workers.dispatch_recovery_worker.recover_dispatch_task",
            "schedule": float(settings.dispatch_recovery_interval_seconds),
            "options": {"expires": 2 * settings.dispatch_recovery_interval_seconds},
        },
    },
)


# Declare the dead-letter binding without making it a worker consumption queue.
@celeryd_after_setup.connect
def declare_dead_letters(instance, **_kwargs):
    with instance.app.connection_for_write() as connection:
        instance.app.amqp.queues["dispatch.dlq"](connection.default_channel).declare()


@worker_process_init.connect
def reset_worker_connections(**_kwargs) -> None:
    from app.core.redis import close_redis, init_redis
    from app.database import engine

    engine.dispose(close=False)
    close_redis()
    init_redis()
