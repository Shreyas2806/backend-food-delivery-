# Phase 7 · Implementation and verification

[Startup, SSE examples, diagrams, configuration and simulators](README.md#start-and-track-an-order)

## Technical walkthrough

1. FastAPI validates the bearer token, account and order ownership before opening a stream. The access record retains the user ID, role, expiry and order ID. A shared reader batches current order and account checks in short-lived database sessions.
2. Each API process manages its own clients and shares Redis subscriptions. The stream buffers notifications before its initial read. Assignment changes replace the rider subscription, clear movement history and fetch the current position. No PostgreSQL query is required for a normal GPS event.
3. Status and assignment commits publish lightweight notifications. The service reloads authoritative state, so uncommitted work cannot become a tracking event. Redis failures clear live estimates, trigger bounded subscription retries and leave committed orders intact.
4. An assigned READY order includes travel to pickup, the customer leg and pickup time. PICKED_UP drops the first leg and buffer. The API uses geographic distance, a tunable road multiplier, recent speed and exponential smoothing. It does not invent a preparation time.
5. Each connection has bounded buffering. Slow receivers can skip intermediate GPS samples. A new connection always fetches a fresh snapshot. Delivered and cancelled orders close without exposing subsequent rider positions.

## Component map

| Path | Responsibility |
| --- | --- |
| `app/routes/tracking.py` | Bearer authentication, HTTP headers, OpenAPI |
| `app/schemas/tracking.py` | Validated Redis messages and outbound data |
| `app/services/tracking_service.py` | Authorization, batched reads, state reconciliation and stream lifecycle |
| `app/services/eta_service.py` | Distance, freshness, speed smoothing and UTC arrival estimates |
| `app/realtime/` | Connection management, post-commit notifications, SSE formatting and send timeout |
| `scripts/` | Real HTTP simulator and configurable concurrent client runner |
| `tests/` | Unit checks and live Uvicorn streaming checks |

## Focused verification

**15 passed, 0 failed, 0 skipped** in 16.16 seconds. One warning concerned Starlette's existing HTTPX TestClient integration. The streaming tests used real Uvicorn sockets and HTTPX clients with isolated PostgreSQL and Redis services. The existing Phase 6 dispatch service generated test offers directly. The complete RabbitMQ workflow remains in the final test plan.

| Component | Status | Evidence or scope |
| --- | --- | --- |
| Existing Phase 1 | NOT TESTED | Full regression deferred |
| Existing Phase 2 | NOT TESTED | Tracking exercised bearer authentication only |
| Existing Phase 3 | NOT TESTED | Tracking exercised order transitions |
| Existing Phase 4 | NOT TESTED | Smoke fixtures created paid orders |
| Existing Phase 5 | NOT TESTED | GPS POST and Redis delivery exercised |
| Existing Phase 6 | NOT TESTED | Offer creation, acceptance and delivery exercised |
| SSE endpoint | PASS | Real HTTP event stream and required headers |
| Customer authorization | PASS | Owner, admin, forbidden roles, other customer, missing and invalid tokens, inactive accounts |
| Initial snapshot | PASS | Unassigned, assigned and terminal orders |
| Live rider location updates | PASS | Matched coordinates and timestamps |
| Order status events | PASS | ACCEPTED, READY, PICKED_UP, DELIVERED and CANCELLED |
| Rider assignment events | PASS | Live assignment and changed rider subscription |
| Redis Pub/Sub integration | PASS | Separate API processes published and consumed events |
| Haversine distance | PASS | Known distance, invalid and identical coordinates |
| Dynamic ETA | PASS | Pickup and destination legs, movement in either direction |
| Speed smoothing | PASS | EMA, invalid speed, jumps, noise and stale inputs |
| Rider offline detection | PASS | Default 60-second boundary in unit check, shortened stream deadline with no GPS |
| Heartbeats | PASS | Idle SSE comments |
| Customer reconnection | PASS | Fresh snapshot after missed updates |
| Terminal handling | PASS | Final event, EOF and location-free terminal snapshot |
| Redis failure recovery | PASS | Dropped test Pub/Sub socket, automatic resubscription and post-commit publish failure |
| Slow client protection | PASS | Bounded control queue and coalesced latest GPS slot |
| Location privacy | PASS | Different orders, independent customers, changed rider, terminal snapshots |
| Concurrent SSE connections | PASS | Two devices and two independent customers, subscription cleanup and idle SQL pool |
| Tracking simulator | NOT TESTED | CLI arguments checked, real full-flow run deferred |
| Swagger documentation | PASS | OpenAPI bearer security and text/event-stream media type |
| Existing data preservation | VERIFIED | No migration, test infrastructure isolated, original credentials and volumes retained |

### Measurement scope

Two live local observations took **53.6 ms** and **53.1 ms** from sending a GPS update to receiving the corresponding event. These include the HTTP write and the stream delivery on the same client clock. A slow socket timeout, a complete Redis server restart, a full minute of real rider silence, the 10/100/300/500-device runs and sustained city-scale throughput have not been benchmarked. No claim of 50,000 orders per day is made.

## Completion checklist

- [x] Authenticated tracking route, current snapshot and terminal privacy.
- [x] Post-commit order and assignment notices, GPS forwarding and dynamic ETA.
- [x] Async subscription sharing, bounded buffers, recovery, expiry and cleanup.
- [x] Real streaming tests, evaluation simulator, load runner, documentation and commands.
- [ ] Final validation after all requested phases. Rebuild the stack, run the complete regression suite, test a real broker-backed delivery, restart the isolated Redis service, and measure larger workloads.

## New files

- [app/realtime/__init__.py](app/realtime/__init__.py)
- [app/realtime/connection_manager.py](app/realtime/connection_manager.py)
- [app/realtime/event_publisher.py](app/realtime/event_publisher.py)
- [app/realtime/sse.py](app/realtime/sse.py)
- [app/routes/tracking.py](app/routes/tracking.py)
- [app/schemas/tracking.py](app/schemas/tracking.py)
- [app/services/eta_service.py](app/services/eta_service.py)
- [app/services/tracking_service.py](app/services/tracking_service.py)
- [scripts/simulate_tracking.py](scripts/simulate_tracking.py)
- [scripts/tracking_load_test.py](scripts/tracking_load_test.py)
- [tests/test_eta.py](tests/test_eta.py)
- [tests/test_tracking.py](tests/test_tracking.py)
- [tests/test_tracking_authorization.py](tests/test_tracking_authorization.py)
- [tests/test_tracking_concurrency.py](tests/test_tracking_concurrency.py)
- [tests/test_tracking_events.py](tests/test_tracking_events.py)
- [tests/test_tracking_reconnection.py](tests/test_tracking_reconnection.py)
- [tests/tracking_support.py](tests/tracking_support.py)
- [PHASE7.md](PHASE7.md)

## Modified files

- [.env.example](.env.example)
- [Dockerfile](Dockerfile)
- [README.md](README.md)
- [app/core/config.py](app/core/config.py)
- [app/core/dependencies.py](app/core/dependencies.py)
- [app/core/redis.py](app/core/redis.py)
- [app/main.py](app/main.py)
- [app/services/assignment_service.py](app/services/assignment_service.py)
- [app/services/geo_service.py](app/services/geo_service.py)
- [app/services/location_service.py](app/services/location_service.py)
- [app/services/order_service.py](app/services/order_service.py)
- [compose.evaluation.yaml](compose.evaluation.yaml)
- [tests/test_dispatch_recovery.py](tests/test_dispatch_recovery.py)
