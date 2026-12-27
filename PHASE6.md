# Phase 6 implementation and verification

The starting checkout already included the Phase 6 tables, READY outbox insertion, offer endpoints and part of the worker logic. This pass completed dispatch and corrected observed races, missing recovery paths, worker startup problems and test isolation. See [README](README.md) for the six diagrams, exact PowerShell commands, API contracts, dispatch rules and operating procedures.

## Implementation checklist

- [x] Keep READY, status history and the outbox event in one commit. Publish persistent tasks with confirmations, reclaim abandoned leases and ignore late publisher completions.
- [x] Use the restaurant pickup location, presence TTL, availability and remaining capacity. Expand to the maximum radius and retry after a cooldown when riders are exhausted.
- [x] Reserve slots using live pending offers under the rider lock. Refresh rows after lock waits. Guard assignment with conditional updates and unique indexes. Release capacity once on delivery.
- [x] Run expiration, recovery and cleanup independently. Audit capacity without silently repairing it. Add admin metrics and guarded replay.
- [x] Add race tests, real broker and worker tests, HTTP simulation, database checks, Swagger descriptions and startup instructions.
- [ ] At final acceptance, apply the migrations to the intended development stack and repeat the full tests and workload on the final revision.

## Structure and schema

```text
app/
  core/       settings, authentication, Redis, Celery routing
  models/     orders, riders, delivery_offers, dispatch_outbox
  routes/     orders, offers, dispatch monitoring
  schemas/    request and response contracts
  services/   dispatch, lock helpers, reservations, acceptance, outbox
  workers/    publisher, dispatch, expiration, recovery, location cleanup
alembic/versions/   additive migrations 0004 and 0005
scripts/            HTTP simulators
tests/              regression, concurrency and live worker integration
```

Migration 0004 adds nullable `orders.assigned_at`, the offer and outbox enums, `delivery_offers` and `dispatch_outbox`. Migration 0005 indexes unassigned paid READY orders by age and outbox history by order and creation time. The user, rider and restaurant mappings now match the original migration's timezone and uniqueness definitions. An isolated database upgraded to head and passed `alembic check`. Development remained at 0003 during implementation. No development tables, volumes or credentials were reset.

## Verification

These results describe the completed runs before final CLI, publisher, scheduling and simulator refinements. The starting suite had 41 passes and 5 failures. The expanded run finished with **82 passed, 0 failed, 0 skipped** in 141.04 seconds, with one Starlette TestClient deprecation warning. The sprint added nine concurrency tests. The 100 simultaneous acceptance requests returned the same effective assignment with one active delivery. A real 30-second test observed a replacement offer 0.68 seconds after the deadline. A separate broker restart check verified a persistent message survived and was consumed after restart.

| Component | Status | Evidence |
| --- | --- | --- |
| Phase 1 | PASS | Health, readiness and fresh migrations |
| Phase 2 | PASS | JWT, roles and evaluation actors |
| Phase 3 | PASS | Orders, state machine, permissions and idempotency |
| Phase 4 | PASS | Signed payment, replay and payment races |
| Phase 5 | PASS | GEO, presence, availability and location races |
| RabbitMQ connectivity | PASS | Confirmed publication and real restart |
| Celery worker execution | PASS | Worker subprocesses and scheduled tasks |
| Transactional outbox | PASS | Outage, lease reclaim and concurrent publishers |
| Asynchronous dispatch | PASS | READY through publisher and broker to live worker |
| Nearest-rider selection | PASS | Eligibility, distance ties and maximum radius |
| Pending capacity reservation | PASS | Concurrent workers and reserved nearest rider |
| Offer generation | PASS | Real worker and duplicate tasks |
| Offer retrieval | PASS | Ownership, empty response and exclusions |
| Offer acceptance | PASS | Idempotent success and conflicts |
| Offer rejection | PASS | Redispatch and acceptance race |
| 30-second expiration | PASS | Real deadline and delayed lock check |
| Automatic reassignment | PASS | Second rider accepted after timeout |
| Double assignment prevention | PASS | Concurrent HTTP requests and SQL audit |
| Capacity enforcement | PASS | Last-slot race and workload audit |
| Capacity release | PASS | Repeated delivery and reuse |
| Worker crash recovery | PASS | Abrupt process exit before and after commit |
| Duplicate message protection | PASS | Redelivery produced one offer |
| 100-rider simulation | PASS | 2,400 successful GPS updates |
| 300-order simulation | PASS | 300 READY, 299 delivered, 1 pending |
| Concurrency integration tests | PASS | Independent PostgreSQL sessions and HTTP requests |
| Swagger documentation | PASS | OpenAPI schema and dispatch route checked in test API |
| Existing data preservation | VERIFIED | Isolated Compose projects, original development database untouched |
| New replay CLI and delayed capacity-reuse tests | NOT TESTED | Added after the 82-test run |
| Final full regression and repeat workload | NOT TESTED | Deferred for final acceptance |

## Workload

The first run created 132 orders within the requested workload window. After increasing API processes to three and limiting polling, a separate evaluation project ran 100 moving riders, 10 restaurants, 300 customers, capacity two and a two-second simulated delivery interval. The workload window was 120 seconds. In-flight responses drained before the final SQL audit at 121.36 seconds. These are end-of-run measurements.

| Measurement | Result |
| --- | ---: |
| Created / paid / READY | 300 / 300 / 300 |
| Assigned / delivered / pending | 299 / 299 / 1 |
| Offers / accepted / expired / rejected | 350 / 299 / 17 / 33 |
| Duplicate assignments / assignment mismatches / capacity violations | 0 / 0 / 0 |
| Unexpected HTTP errors | 0 |
| Peak slots per rider / riders reusing capacity | 2 / 42 |
| Mean READY to first offer | 599 ms |
| P50 / P95 / P99 READY to first offer | 558 / 1,072 / 1,160 ms |
| Mean offer to acceptance | 8,011 ms |

The last unassigned order stayed READY and recoverable. An additional workload was stopped when testing was deferred. Neither this short run nor accelerated deliveries establish sustained 50,000-order daily capacity. Real road distances, courier behavior, extended outages, retention and production resource sizing remain outside the measurement. Distance is geographic. Delivery is simulated. PostgreSQL retains historical offers and outbox rows, so storage needs monitoring. The development API still requires a rebuild and migration before its Swagger page will show Phase 6.

## Files created

- [compose.evaluation.yaml](compose.evaluation.yaml)
- [app/services/dispatch_locks.py](app/services/dispatch_locks.py)
- [alembic/versions/20261227_0005_dispatch_indexes.py](alembic/versions/20261227_0005_dispatch_indexes.py)
- [tests/dispatch_support.py](tests/dispatch_support.py)
- [tests/test_capacity.py](tests/test_capacity.py)
- [tests/test_dispatch_concurrency.py](tests/test_dispatch_concurrency.py)
- [tests/test_dispatch_integration.py](tests/test_dispatch_integration.py)
- [tests/test_dispatch_recovery.py](tests/test_dispatch_recovery.py)
- [PHASE6.md](PHASE6.md)

## Files modified

- [.env.example](.env.example)
- [README.md](README.md)
- [app/cli.py](app/cli.py)
- [app/core/celery_app.py](app/core/celery_app.py)
- [app/core/config.py](app/core/config.py)
- [app/database.py](app/database.py)
- [app/main.py](app/main.py)
- [app/models/dispatch_outbox.py](app/models/dispatch_outbox.py)
- [app/models/order.py](app/models/order.py)
- [app/models/restaurant.py](app/models/restaurant.py)
- [app/models/rider.py](app/models/rider.py)
- [app/models/user.py](app/models/user.py)
- [app/routes/dispatch.py](app/routes/dispatch.py)
- [app/routes/offers.py](app/routes/offers.py)
- [app/routes/orders.py](app/routes/orders.py)
- [app/services/assignment_service.py](app/services/assignment_service.py)
- [app/services/capacity_service.py](app/services/capacity_service.py)
- [app/services/dispatch_service.py](app/services/dispatch_service.py)
- [app/services/geo_service.py](app/services/geo_service.py)
- [app/services/offer_service.py](app/services/offer_service.py)
- [app/services/order_service.py](app/services/order_service.py)
- [app/services/outbox_service.py](app/services/outbox_service.py)
- [app/services/rider_availability_service.py](app/services/rider_availability_service.py)
- [app/workers/dispatch_recovery_worker.py](app/workers/dispatch_recovery_worker.py)
- [app/workers/dispatch_worker.py](app/workers/dispatch_worker.py)
- [app/workers/offer_expiration_worker.py](app/workers/offer_expiration_worker.py)
- [app/workers/outbox_worker.py](app/workers/outbox_worker.py)
- [compose.yaml](compose.yaml)
- [scripts/simulate_dispatch.py](scripts/simulate_dispatch.py)
- [tests/conftest.py](tests/conftest.py)
- [tests/test_assignment.py](tests/test_assignment.py)
