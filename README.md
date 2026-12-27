# Tomato delivery backend

[AI verification](PHASE8.md) | [Testing](PHASE9.md) | [Dispatch options](PHASE11.md)

The FastAPI service uses PostgreSQL for authoritative state, Redis for rider presence and event distribution, and a transactional outbox with RabbitMQ and Celery for dispatch. Signed payment.succeeded is the current webhook contract. payment.failed is intentionally rejected with HTTP 400, including on replay. No automatic refund is implied by a cancellation.

## Isolated regression

Run these commands in PowerShell. Use a new project name for each independent dataset. The suite recreates only test tables. Avoid starting an external worker against the pytest broker because the integration tests own their workers.

```powershell
Set-Location D:\tomato
$project = "tomato-test-" + [guid]::NewGuid().ToString("N").Substring(0,8)
docker compose -p $project -f compose.test.yaml build test-api
docker compose -p $project -f compose.test.yaml up -d --wait test-db test-redis test-rabbitmq
docker compose -p $project -f compose.test.yaml run --rm --no-deps -T -e COVERAGE_FILE=/tmp/test.cov test-api pytest -q -p no:cacheprovider --cov=app
docker compose -p $project -f compose.test.yaml stop
```

For live-provider and stress commands, use [Testing](PHASE9.md) and [Dispatch options](PHASE11.md). Keep credentials in the deployment secret store. Do not put keys in scripts.

## Start and track an order

Keep the existing `.env` and volumes. For a fresh installation, follow the credential setup in the dispatch section below. The commands run in Windows PowerShell.

```powershell
Set-Location D:\tomato
docker compose build
docker compose up -d --wait db redis rabbitmq
docker compose run --rm --no-deps api alembic upgrade head
docker compose up -d api location-cleanup outbox-worker celery-worker celery-beat
Invoke-RestMethod http://localhost:8000/ready
curl.exe -N -H "Authorization: Bearer <TOKEN>" "http://localhost:8000/api/orders/<ORDER_ID>/track"
```

Replace the placeholders with the order owner's bearer token and order UUID. The endpoint is `GET /api/orders/{id}/track`. Admins can monitor orders. Rider and restaurant tokens are denied. A missing, invalid, expired or inactive identity receives 401, a forbidden role or another customer's order receives 403, and a missing order receives 404. Ownership is checked before the response opens. Never put the token in the URL.

SSE fits one-way updates over HTTP. Riders continue to send GPS through authenticated POST requests. A WebSocket would also provide a bidirectional channel that this workflow does not require. Browser clients can use streaming `fetch` to set the Authorization header. Native EventSource cannot set that header. Swagger documents the endpoint but may buffer the output. Disable reverse-proxy buffering and set idle timeouts longer than the heartbeat interval.

## Stream architecture

```mermaid
flowchart LR
  Rider -->|GPS POST| API[FastAPI]
  API -->|Atomic GEO, TTL, hash and publish| Redis[(Redis)]
  API -->|Commit order or assignment| DB[(PostgreSQL)]
  API -->|Post-commit notification| Redis
  Redis --> A[Shared reader in API process A]
  Redis --> B[Shared reader in API process B]
  DB -->|Batched ownership and state reads| A
  DB -->|Batched ownership and state reads| B
  A -->|SSE| Phone
  A -->|SSE| Tablet
  B -->|SSE| Other[Other authorized subscribers]
```

Each process opens one asynchronous Pub/Sub reader on demand. A bounded pool reads snapshots. The reader subscribes only to channels with local listeners and waits for subscription acknowledgements. Each client has a bounded control queue and one replaceable GPS sample. Pending order changes take priority. A blocked network send times out. Closing the stream drops references and releases unused subscriptions. Short database reads batch up to 256 requests. An idle connection holds no SQLAlchemy session, worker thread or Celery task.

Order and assignment notifications use `tomato:order:{id}:status` and `tomato:order:{id}:assignment` after commit. They trigger an authoritative reload. Failed publication cannot undo the order. The dispatch outbox remains responsible for durable dispatch. GPS uses the existing atomic Redis update and `tomato:rider:{id}:location_updates`. Channel identity, message size, timestamps and coordinate ranges are checked. A delayed GPS write cannot overwrite a newer location.

## Complete delivery flow

```mermaid
sequenceDiagram
  participant C as Customer
  participant API
  participant R as Restaurant
  participant W as Dispatch
  participant D as Rider
  C->>API: Create PLACED order with idempotency key
  C->>API: Pay via signed mock webhook
  C->>API: GET track with bearer token
  API-->>C: snapshot
  R->>API: ACCEPTED then prepare food
  API-->>C: order_status ACCEPTED
  R->>API: READY
  API-->>C: order_status READY
  API->>W: Transactional outbox and RabbitMQ
  W-->>D: Offer available through rider offers API
  D->>API: Accept offer
  API-->>C: rider_assigned with location and ETA
  D->>API: Send GPS while approaching pickup
  API-->>C: location_update and eta_update
  D->>API: PICKED_UP
  API-->>C: order_status and revised ETA
  D->>API: Send GPS toward destination
  API-->>C: location_update
  D->>API: DELIVERED
  API-->>C: delivered, zero ETA, stream closes
```

### Assignment and privacy

```mermaid
flowchart TD
  A[Validate JWT, account, role and ownership] --> B[Subscribe to order and buffer notices]
  B --> C[Reload committed state]
  C -->|Unassigned| D[Wait for order notifications]
  D --> C
  C -->|Assigned| E[Drop old rider channel and movement history]
  E --> F[Subscribe to assigned rider and read current GPS]
  F --> G[Send current position and order-specific estimate]
  G -->|Changed assignment| C
  C -->|Terminal| H[Send final state without GPS and close]
```

Only the assigned rider's coordinates are included while READY or PICKED_UP. Customers never receive the restaurant coordinates, another order ID, another customer's address, the rider's contact information or Redis channel names. Customers sharing a rider get independent estimates for their own destinations. At delivery or cancellation, the stream ends. A later subscription receives one terminal snapshot without live coordinates. Stop automatic reconnection on any terminal status.

### SSE contract

Responses use `text/event-stream`, `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no`. Each UTF-8 event includes a name, one JSON data line and a blank line. The first active snapshot includes a retry hint. A shortened example follows.

```text
retry: 3000
event: snapshot
data: {"order_id":"00000000-0000-0000-0000-000000000001","status":"READY","tracking_stage":"SEARCHING_FOR_RIDER","rider_id":null,"location":null,"eta_minutes":null,"timestamp":"2026-12-27T10:00:00Z"}

: heartbeat

```

| Event | Meaning |
| --- | --- |
| `snapshot` | Current authoritative state on connect, reconnect and recovery |
| `order_status`, `rider_assigned` | Committed lifecycle or assignment changes |
| `location_update`, `eta_update` | Fresh position and a changed distance or rounded ETA |
| `rider_offline`, `rider_online` | GPS became unavailable or resumed |
| `tracking_unavailable` | Temporary dependency failure, no live position or ETA |
| `delivered`, `cancelled` | Final state, then EOF |

All business events include `order_id`, `status` and UTC `timestamp`. The shared payload also provides `rider_id`, `tracking_stage`, `location` with lat/lng, `distance_km`, `eta_minutes`, `estimated_arrival_at`, `is_rider_online`, `last_location_at` and an optional message. Missing information is null. Heartbeat comments do not update rider presence.

## How ETA works

```mermaid
flowchart TD
  A[Order snapshot] --> B{Status}
  B -->|Delivered| C[Zero distance and minutes]
  B -->|Placed, accepted or cancelled| D[No ETA]
  B -->|Ready or picked up| E{Assigned and fresh GPS?}
  E -->|No| D
  E -->|Yes| F{Picked up?}
  F -->|No| G[Rider to restaurant plus restaurant to delivery]
  F -->|Yes| H[Rider to delivery]
  G --> I[Apply road factor once]
  H --> I
  I --> J[Divide by smoothed speed]
  J --> K[Add pickup buffer only before pickup and round up]
```

Haversine computes the great-circle distance between two points with angles in radians. The Earth radius is 6,371 km. The intermediate value is clamped to the interval from zero to one to avoid floating-point errors at antipodes.

```text
a = sin²(Δlat/2) + cos(lat1) × cos(lat2) × sin²(Δlng/2)
km = 2 × 6371 × atan2(√a, √(1−a))
observed km/h = sample distance × 3600 / elapsed seconds
smoothed speed = α × observed speed + (1−α) × previous speed
road km = sum of remaining geographic legs × road factor
ETA minutes = ceil(60 × road km / effective speed + applicable buffer)
```

The first sample uses the default speed. Movement history is limited to one previous sample and a running speed per stream. Stale samples, very short time gaps and implausible speed jumps do not set the speed. Sub-five-metre changes are treated as noise. Stationary readings over a normal interval ease speed toward the minimum. The road multiplier applies only to remaining distance. The arrival time is UTC plus the rounded minutes. For example, 5 km × 1.3 at 20 km/h plus two minutes rounds up to 22 minutes. The ETA may increase. There is no invented kitchen preparation time.

## Offline, recovery and reconnection

Freshness expires on a timer even without a Redis expiration message. After 60 seconds of silence, `rider_offline` clears the live coordinates and ETA. The last observation time can remain visible. Fresh GPS produces `rider_online`. Neither event changes assignment or cancels the order.

```mermaid
flowchart LR
  A[Redis subscription failure] --> B[Clear live data and send tracking_unavailable]
  B --> C[Bounded exponential backoff with jitter]
  C -->|Still down| C
  C -->|Connected| D[Restore and confirm channels]
  D --> E[Reload PostgreSQL and current Redis location]
  E --> F[Fresh snapshot and live updates]
```

```mermaid
sequenceDiagram
  participant C as Client
  participant API
  participant S as PostgreSQL and Redis
  C--xAPI: Network disconnect
  API->>API: Remove local listener
  C->>API: Reconnect with valid bearer token
  API->>S: Authorize, subscribe and read latest state
  API-->>C: Fresh snapshot
  API-->>C: Resume events while active
```

Redis Pub/Sub is transient. `Last-Event-ID` is accepted as a reconnect hint. No event history is replayed and no process-local IDs are presented as a global sequence. A fresh snapshot replaces client state. Reconciliation also repairs missed business notices. JWT expiry closes the stream. Account activity and authorization are checked on state reloads and at least as frequently as the configured recheck interval under normal operation. A database failure during reauthorization closes the stream.

## Tracking configuration

The following estimates are tunable assumptions. Redis uses the existing host, port, DB, password and socket settings. No secrets belong in a stream URL.

| Setting | Default | Purpose |
| --- | ---: | --- |
| TRACKING_HEARTBEAT_SECONDS | 15 | Idle keep-alive comment |
| TRACKING_RECONNECT_MILLISECONDS | 3000 | Client retry hint |
| TRACKING_RECONCILE_INTERVAL_SECONDS | 10 | Refresh state after missed notifications |
| TRACKING_AUTH_RECHECK_SECONDS | 30 | Maximum interval between account checks |
| TRACKING_CLIENT_QUEUE_SIZE | 50 | Control signals per client |
| TRACKING_EVENT_MAX_BYTES | 16384 | Incoming and outgoing event size limit |
| TRACKING_SEND_TIMEOUT_SECONDS | 10 | Slow socket cutoff |
| ETA_DEFAULT_SPEED_KMPH | 20 | Fallback speed |
| ETA_MIN_SPEED_KMPH / ETA_MAX_SPEED_KMPH | 5 / 60 | Effective speed bounds |
| ETA_ROAD_DISTANCE_FACTOR | 1.3 | Geographic distance adjustment |
| ETA_PICKUP_BUFFER_MINUTES | 2 | Before pickup only |
| ETA_SMOOTHING_FACTOR | 0.3 | Weight of current movement |
| ETA_MAX_LOCATION_AGE_SECONDS | 60 | Capped by RIDER_LOCATION_TTL_SECONDS |

## Simulate tracking and run tests

Use a separate evaluation stack with fresh actors. The override enables actor generation only in the isolated API and publishes no host ports. Use a fresh project for independent workloads so older online riders cannot receive simulated offers.

```powershell
$project = "tomato-tracking-" + (Get-Date -Format "yyyyMMddHHmmss")
$stack = @("-p", $project, "-f", "compose.yaml", "-f", "compose.evaluation.yaml")
docker compose @stack --profile simulation build
docker compose @stack up -d --wait db redis rabbitmq
docker compose @stack run --rm --no-deps api alembic upgrade head
docker compose @stack up -d --wait
docker compose @stack run --rm --no-deps --entrypoint python simulator scripts/simulate_tracking.py --duration 120 --interval 5
docker compose @stack stop
```

For a concurrent run substitute `scripts/tracking_load_test.py --connections 100 --duration 120` in the simulator command. The following host commands assume an isolated API on localhost with evaluation actors enabled and matching webhook credentials.

```powershell
python scripts/simulate_tracking.py
python scripts/simulate_tracking.py --interval 5 --duration 120 --seed 42
python scripts/simulate_tracking.py --simulate-offline --simulate-reconnect
python scripts/simulate_tracking.py --simulate-stop --customers 2 --devices 2
python scripts/tracking_load_test.py --connections 100 --duration 120 --location-interval 5
docker compose --profile test run --rm --build test pytest -q -p no:cacheprovider tests/test_eta.py tests/test_tracking.py tests/test_tracking_authorization.py tests/test_tracking_events.py tests/test_tracking_reconnection.py tests/test_tracking_concurrency.py
```

The simulator signs actual mock webhooks and uses HTTP for every business operation. Duration is simulated travel time, rounded to whole movement steps. Setup, dispatch, optional stops and offline periods add time. Load mode distributes devices across up to ten customers by default. Use `--customers` to change the number of separate orders. Choose 10, 100, 300 or 500 connections according to host limits. Latency pairs each rider UUID and server GPS timestamp with the corresponding POST start and SSE receipt on one monotonic client clock. Metrics separate connection attempts, accepted streams, concurrent peak, reconnects, unavailable events, latency percentiles, missed terminal events and unclean closes. Server-only metrics remain null unless measured separately. Use `docker stats --no-stream` for container memory.

### Measurements and limits

Two isolated HTTP smoke runs measured **53.6 ms** and **53.1 ms** from GPS POST start to receipt of the corresponding SSE location update. The [verification report](PHASE7.md) distinguishes short checks from deferred load tests. These local samples do not establish production throughput. ETA does not know traffic, road layout or the stop sequence for riders carrying several orders. Each device starts with default speed after reconnect. Missed notifications can delay state changes until reconciliation. Future support features can reuse the authorized tracking snapshot and stage without exposing private rider histories. No AI or frontend was added.

---

## Phase 6 dispatch reference

Tomato is a food delivery API built with FastAPI, PostgreSQL 16, Redis GEO, RabbitMQ and Celery. A restaurant marks a paid order READY. A background worker offers it to one rider at a time. The rider has 30 seconds to accept. An assignment leaves the order READY until pickup.

See [verification and changes](PHASE6.md) for measured results and [Swagger](http://localhost:8000/docs) for the API. All commands below use PowerShell from the project root.

## Run locally

Keep an existing `.env` and its credentials. On a fresh checkout only, copy `.env.example` to `.env` and set independent random values for the database password, JWT secret, webhook secret and broker password. RabbitMQ uses its configured user and vhost on first initialization. Preserve its hostname and named volume on subsequent starts.

```powershell
Set-Location D:\tomato
docker compose build
docker compose up -d --wait db redis rabbitmq
docker compose run --rm --no-deps api alembic upgrade head
docker compose run --rm --no-deps api alembic check
docker compose up -d api location-cleanup outbox-worker celery-worker celery-beat
Invoke-RestMethod http://localhost:8000/ready
Start-Process http://localhost:8000/docs
```

Migrate before starting new application processes. Never remove the database volumes to upgrade. `/health` reports process health. `/ready` checks PostgreSQL and Redis. The API can still commit READY events during a broker outage. Check dispatch separately using the commands below.

## Architecture

```mermaid
flowchart LR
  Restaurant -->|READY| API[FastAPI]
  Rider -->|GPS, offers, acceptance, delivery| API
  API -->|Order, history, outbox| PG[(PostgreSQL)]
  API -->|GPS and 60 s presence| Redis[(Redis GEO)]
  PG --> Publisher[Outbox publisher]
  Publisher -->|Persistent task and confirm| MQ[RabbitMQ]
  Beat[One Celery Beat] -->|Periodic tasks| MQ
  MQ --> Dispatch[Dispatch worker]
  MQ --> Expiry[Expiration worker]
  MQ --> Recovery[Recovery worker]
  Dispatch --> Redis
  Dispatch -->|Offer reservation| PG
  Expiry --> PG
  Recovery --> PG
  MQ -->|Rejected tasks| DLQ[dispatch.dlq]
```

- PostgreSQL stores users, orders, payments, offers, reservations and capacity. Redis keeps short-lived location data. The standalone `location-cleanup` service removes stale spatial entries.
- RabbitMQ 4.4.2 runs on internal port 5672. Its local [management console](http://127.0.0.1:15672) uses the application broker credentials. The `tomato` direct exchange routes persistent JSON tasks to durable `dispatch`, `offer_expiration` and `dispatch_recovery` queues. A separate `dispatch.dlx` exchange routes rejected messages to `dispatch.dlq`.
- One Beat scheduler writes its local schedule to `/tmp` as the unprivileged image user. The database holds durable deadlines. The Celery worker consumes all three work queues with four child processes by default. Each task opens its own SQLAlchemy session. Child processes reset inherited connection pools. Gossip, mingle and remote control are disabled because this Celery version's temporary control queues conflict with RabbitMQ 4.4 defaults.
- To add consumers, run `docker compose up -d --scale celery-worker=2`. Budget PostgreSQL connections across all processes. Keep only one Beat instance. Each API process admits up to 24 concurrent session dependencies before synchronous authentication, leaving pool headroom for webhooks and health checks.

## READY and the transactional outbox

```mermaid
sequenceDiagram
  participant Restaurant
  participant API
  participant PG as PostgreSQL
  participant P as Publisher
  participant MQ as RabbitMQ
  Restaurant->>API: POST order status READY
  API->>PG: Lock order and validate ownership
  API->>PG: Commit READY, ready_at, history and ORDER_READY together
  API-->>Restaurant: HTTP 200
  P->>PG: Claim due rows with SKIP LOCKED and commit 30 s leases
  P->>MQ: Publish order UUID
  alt Confirmed
    MQ-->>P: Confirm
    P->>PG: Mark this lease PUBLISHED
  else Failure or publisher death
    P->>PG: Back off or let the lease expire
  end
```

A failed transaction saves none of the READY changes. After commit an outbox publisher can always find the work. It releases database locks before contacting RabbitMQ. Multiple publishers skip locked rows. Each completion checks the lease's start timestamp so a previous publisher cannot overwrite a newer claim. If a publisher dies after confirmation, a duplicate can be sent. Delivery is **at least once**. Consumers recheck current order state on every attempt.

## Rider selection and reservations

1. Require a paid, unassigned READY order. Ignore duplicate tasks for orders with a pending or accepted offer.
2. Search from the restaurant using Redis GEO, batch-check presence keys and join eligible riders with active users. Count live reservations using the rider/status/expiry index in the same bulk query. Sort by distance and then UUID.
3. Start at 5 km and expand by 2 km, including the 20 km boundary. Exhaust each candidate batch before expanding. Retry the next candidate if its predecessor just became ineligible. Prefer untried riders. Only revisit previous riders after exhausting the search and waiting through their cooldown.
4. Lock the order and rider, recheck eligibility and the latest attempt number, then count unexpired pending offers under the rider lock. When `active_orders + live_pending < capacity`, insert a PENDING offer. Its expiry is the PostgreSQL wall clock at creation plus 30 seconds.
5. If no slot is free, keep the order READY. Schedule a delayed outbox retry with exponential backoff, jitter and a ceiling. Duplicate misses are coalesced. Recovery considers older READY orders first. A released slot can be reused on the next attempt.

```mermaid
stateDiagram-v2
  [*] --> PENDING
  PENDING --> ACCEPTED: Owner accepts before deadline
  PENDING --> REJECTED: Owner declines
  PENDING --> EXPIRED: Deadline reached
  PENDING --> CANCELLED: Order no longer eligible
  ACCEPTED --> [*]
  EXPIRED --> [*]
  REJECTED --> [*]
  CANCELLED --> [*]
```

Each reassignment creates another historical offer with the next attempt number. Partial unique indexes allow at most one PENDING and one ACCEPTED row per order. A unique constraint protects the attempt number.

## HTTP flow

Authenticate using `Authorization: Bearer <token>`. Use the rider profile UUID from `/api/riders/me`, distinct from the user UUID. Only the owning rider can read or respond to an offer.

| Operation | Contract |
| --- | --- |
| `GET /api/riders/{id}/offers` | Live PENDING offers for unassigned READY orders, ordered by offer time and ID. Returns `{"offers":[{"offer_id":"…","order_id":"…"}]}` or `{"offers":[]}`. |
| `POST /api/riders/{id}/offers/{offerId}/accept` | No body. Assign atomically. Returns 200 on success or same-assignment retry, 409 on a late or conflicting acceptance. |
| `POST /api/riders/{id}/offers/{offerId}/reject` | Optional `{"reason":"Too far"}`. Record rejection and queue the next search together. |
| `GET /api/orders/{id}` | Check status and rider ID using an authorized account. |
| `POST /api/orders/{id}/status` | Restaurant sends ACCEPTED then READY. Assigned rider sends PICKED_UP then DELIVERED. |
| `GET /api/admin/dispatch/stats` | Admin-only operational metrics. |

```mermaid
sequenceDiagram
  participant A as Acceptance A
  participant PG as PostgreSQL
  participant B as Acceptance B
  A->>PG: Lock order, rider, offer
  B->>PG: Wait for same order lock
  A->>PG: Validate deadline, presence, capacity and payment
  A->>PG: Commit counter increment, assignment and ACCEPTED
  PG-->>B: Lock and reload current rows
  B->>PG: Recognize previous acceptance
  PG-->>B: Return original assignment without increment
```

The lock order is **order → rider → offer**. Every locked row is refreshed even if the SQLAlchemy session already saw it. The API reads `clock_timestamp()` after any lock wait and checks again after Redis I/O. PostgreSQL conditional updates and the rider capacity check constraint protect the counter. The accepted offer replaces its reservation with one active delivery in the same commit. Delivery locks the order then the rider, releases capacity once and keeps the historical rider ID. Existing cancellation rules allow cancellation before READY only.

## Expiration and reassignment

```mermaid
flowchart TD
  A[Beat schedules expiration every second] --> B[Select up to 100 overdue pending offers]
  B --> C[Lock order, rider, offer and recheck]
  C -->|Already handled| D[Skip]
  C -->|Still due| E[Commit EXPIRED and redispatch event]
  F[Rider rejects] --> G[Commit REJECTED and redispatch event]
  E --> H[Outbox publisher]
  G --> H
  H --> I[Offer to next eligible rider]
```

The deadline applies even when Beat is down. Late acceptance fails and expired reservations immediately stop counting. Recording EXPIRED and creating a replacement can take a scheduler tick plus queue latency. Rejection releases capacity at commit. A rider whose presence key expires after 60 seconds cannot accept or receive a new offer.

## Recovery and operations

```mermaid
flowchart TD
  A[Fault] --> B{Stage}
  B -->|Publisher| C[Backoff or reclaim abandoned lease]
  B -->|Worker lost| D[Redeliver unacknowledged task]
  B -->|Transient database or Redis failure| E[Up to five retries with jitter]
  E -->|Exhausted| F[Dead-letter queue]
  B -->|Invalid payload| F
  G[Periodic recovery] --> H[Find paid READY orders without live work]
  H --> I[Enqueue bounded oldest-first batch]
  C --> J[Dispatch rechecks PostgreSQL]
  D --> J
  I --> J
```

The publisher marks an event FAILED after ten unsuccessful attempts. Recovery also considers such orders, skips pending work and gives newly published tasks time to arrive. It cancels orphaned reservations and audits a rotating page of rider counters against assigned READY and PICKED_UP orders. It logs `CAPACITY_MISMATCH` for investigation and never rewrites counters during the audit.

```powershell
docker compose ps
docker compose logs --tail 60 celery-worker celery-beat outbox-worker
docker compose exec rabbitmq rabbitmq-diagnostics -q ping
docker compose exec rabbitmq rabbitmqctl list_queues -p tomato name messages_ready messages_unacknowledged consumers
docker compose exec rabbitmq rabbitmqctl list_bindings -p tomato source_name destination_name routing_key
Invoke-RestMethod http://localhost:8000/api/admin/dispatch/stats -Headers @{Authorization="Bearer $env:TOMATO_ADMIN_TOKEN"}
```

Use your configured vhost if different. In the console inspect `dispatch.dlq` using requeue mode. Check the order UUID, task ID and failure logs. Resolve the cause first. For an eligible order missing work, run `docker compose exec api python -m app.cli replay-dispatch <order-uuid>`. This validates the order and queues a clean event from PostgreSQL. Never execute an untrusted dead-letter payload. Confirm the replacement or active assignment before removing an individually reviewed message. Avoid queue purges.

Current gauges are unassigned READY orders, unexpired pending offers, online available riders with spare slots, offline active users with rider profiles, and PENDING or PROCESSING outbox events. Accepted, rejected and expired counts cover retained historical offers. Failed events count retained FAILED outbox records, including earlier failures for orders later recovered.

## Configuration

Use `.env.example` for the full list. Keep secrets in a private `.env`. A nonempty `CELERY_BROKER_URL` overrides the URI built from escaped components. Leave it empty for local Compose.

| Variables | Defaults |
| --- | --- |
| `RABBITMQ_HOST`, `RABBITMQ_PORT`, `RABBITMQ_USER`, `RABBITMQ_VHOST` | rabbitmq, 5672, tomato, tomato |
| `RABBITMQ_PASSWORD` | Set a private password before initializing the volume |
| `CELERY_WORKER_CONCURRENCY`, `CELERY_WORKER_PREFETCH_MULTIPLIER` | 4, 1 |
| `DISPATCH_SEARCH_RADIUS_KM`, `DISPATCH_MAX_RADIUS_KM`, `DISPATCH_RADIUS_INCREMENT_KM` | 5, 20, 2 |
| `DISPATCH_CANDIDATE_LIMIT`, `DISPATCH_ROUND_COOLDOWN_SECONDS` | 20, 60 |
| `DISPATCH_OFFER_TIMEOUT_SECONDS`, `RIDER_LOCATION_TTL_SECONDS` | Keep 30 and 60 for evaluation |
| `DISPATCH_RETRY_INTERVAL_SECONDS`, `DISPATCH_MAX_RETRY_INTERVAL_SECONDS` | 5, 60 |
| `DISPATCH_RECOVERY_INTERVAL_SECONDS`, `OFFER_EXPIRATION_CHECK_INTERVAL_SECONDS` | 10, 1 |
| `OUTBOX_POLL_INTERVAL_SECONDS`, `OUTBOX_BATCH_SIZE` | 1, 100 |

## Automated verification

```powershell
docker compose --profile test run --rm --build test
docker compose --profile test run --rm test pytest -q -p no:cacheprovider tests/test_dispatch_concurrency.py tests/test_dispatch_integration.py
```

The test profile uses isolated PostgreSQL, Redis and RabbitMQ services. Integration tests spawn actual worker processes, Beat and a publisher inside the runner. The tests recreate the test schema and clear test keys and queues. Run one suite at a time. Keep the test database separate from all non-test data.

## Timed evaluation

Use a new project name for each independent run. The override starts three API processes, enables actor generation only in the evaluation stack and removes host ports. The simulator runs inside its private Compose network. Never enable actor generation on a public deployment.

```powershell
$project = "tomato-eval-" + (Get-Date -Format "yyyyMMddHHmmss")
$stack = @("-p", $project, "-f", "compose.yaml", "-f", "compose.evaluation.yaml")
docker compose @stack --profile simulation build
docker compose @stack up -d --wait db redis rabbitmq
docker compose @stack run --rm --no-deps api alembic upgrade head
docker compose @stack run --rm --no-deps api alembic check
docker compose @stack up -d --wait
docker compose @stack run --rm --no-deps simulator --riders 100 --orders 300 --duration 120 --capacity 2
docker compose @stack stop
```

For a local evaluation API already listening on 8000 with actors enabled and matching webhook credentials, the equivalent host commands are shown below. The host audit uses the current Compose database via `psql`. For a different target, set `SIMULATOR_DATABASE_URL` to its matching PostgreSQL connection string before running.

```powershell
python scripts/simulate_dispatch.py --riders 100 --orders 300 --duration 120 --capacity 2
python scripts/simulate_dispatch.py --riders 100 --orders 200
python scripts/simulate_dispatch.py --help
```

The simulator moves riders, signs payments and uses HTTP for every business action. A rider makes one random decision per offer. Ignored offers wait for real expiration. Delivery is accelerated with `--delivery-seconds 2`. The final read-only query checks order IDs, accepted offers, counter consistency and peak overlapping reservations and deliveries. At most 200 slots exist at once in the default workload. Pending includes all created orders short of delivery. Latencies use database timestamps from READY to first offer. See [measured results and limitations](PHASE6.md#workload).

## Rider location reference

- **Redis 7.4 Service & Connection Pooling**: Dedicated `redis` (`redis:7.4-alpine`) and `test-redis` Docker services with `redis-py` `ConnectionPool`, socket/connect timeouts, and FastAPI lifespan management ([app/core/redis.py](app/core/redis.py)).
- **Atomic Location Ingestion (`POST /api/riders/{id}/location`)**: Verifies JWT `RIDER` ownership (`users.id` -> `riders.id`), validates Redis GEO coordinate bounds (`lat` in `[-85.05112878, 85.05112878]`, `lng` in `[-180, 180]`), and executes a single Redis Lua script to atomically update GEO position, 60s online TTL, metadata hash, last-seen sorted set, and Pub/Sub notification.
- **60-Second Offline Detection & Cleanup Worker**: Riders silent for 60 seconds automatically expire from `tomato:rider:{id}:online` and are excluded from all searches. [app/workers/location_cleanup.py](app/workers/location_cleanup.py) periodically cleans stale `GEO` and `last_seen` entries using an atomic Lua check so concurrent fresh pings are never deleted.
- **Nearest Available Rider Search**: [app/services/geo_service.py](app/services/geo_service.py) uses `GEOSEARCH ... FROMLONLAT ... BYRADIUS ... ASC WITHDIST` with batched `MGET` online checks and a single bulk PostgreSQL `JOIN` (`users.is_active`, `riders.is_available`, `riders.active_orders < riders.capacity`), plus progressive expansion if nearby candidates are ineligible.
- **Monitoring & Availability Endpoints**: `GET /api/riders/{id}/location`, `GET /api/riders/{id}/availability`, `PATCH /api/riders/{id}/availability`, and `GET /api/admin/riders/nearby`.
- **Dependency Health Check (`GET /ready`)**: Verifies both PostgreSQL (`SELECT 1`) and Redis (`PING`), returning `503` if either is unavailable.
- **Simulators & Load Tests**: [scripts/simulate_riders.py](scripts/simulate_riders.py) and [scripts/location_load_test.py](scripts/location_load_test.py).

## Redis Key Design

| Key Pattern | Type | Purpose |
|---|---|---|
| `tomato:riders:geo` | GEO / ZSET | Latest `(lng, lat)` coordinates per rider UUID |
| `tomato:rider:{rider_id}:online` | String (`"1"`) | Presence key with `EX 60` TTL |
| `tomato:rider:{rider_id}:location` | Hash | `rider_id`, `lat`, `lng`, `last_seen`, `updated_at` (with TTL) |
| `tomato:riders:last_seen` | ZSET | Score = server Unix timestamp (`last_seen`) for stale cleanup |
| `tomato:rider:{rider_id}:location_updates` | Pub/Sub | JSON `rider.location.updated` events for Phase 7 live tracking |

## Mermaid Architecture Diagrams

### Location Ingestion

```mermaid
sequenceDiagram
  participant Rider as Rider App
  participant API as Tomato FastAPI
  participant PG as PostgreSQL
  participant Redis as Redis 7.4

  Rider->>API: POST /api/riders/{id}/location (lat, lng)
  API->>PG: Verify JWT user & rider ownership (riders.id)
  API->>Redis: EVAL Lua (GEOADD, SET EX 60, HSET, ZADD, PUBLISH)
  Redis-->>API: OK
  API-->>Rider: 200 OK (is_online=true, last_seen)
```

### Offline Detection & Stale Cleanup

```mermaid
flowchart LR
  A["Rider stops sending GPS for 60s"] --> B["Redis expires tomato:rider:{id}:online"]
  B --> C["GEOSEARCH MGET excludes rider immediately"]
  D["Cleanup Worker (30s)"] --> E["ZRANGEBYSCORE last_seen <= now-60"]
  E --> F{"Atomic Lua: online key missing AND score <= cutoff?"}
  F -- Yes --> G["ZREM geo & last_seen, DEL location hash"]
  F -- No --> H["Skip (fresh update arrived)"]
```

### Nearest-Rider Search

```mermaid
flowchart TD
  A["Restaurant (lat, lng) / Admin Nearby"] --> B["Redis GEOSEARCH BYRADIUS ASC WITHDIST"]
  B --> C["Batch MGET tomato:rider:{id}:online"]
  C --> D["Bulk SQL JOIN riders+users (active, available, active_orders < capacity)"]
  D --> E{"Found >= limit or radius exhausted?"}
  E -- No --> F["Expand GEOSEARCH within radius"]
  F --> C
  E -- Yes --> G["Return sorted eligible riders with distance_km & remaining_capacity"]
```

## Docker & Environment Configuration

Redis variables in `.env` (see `.env.example`):

```env
REDIS_HOST=redis
REDIS_PORT=6379
REDIS_DB=0
REDIS_PASSWORD=
REDIS_MAX_CONNECTIONS=100
REDIS_SOCKET_TIMEOUT_SECONDS=3
REDIS_CONNECT_TIMEOUT_SECONDS=3
RIDER_LOCATION_TTL_SECONDS=60
RIDER_LOCATION_UPDATE_INTERVAL_SECONDS=5
RIDER_SEARCH_RADIUS_KM=5
RIDER_MAX_SEARCH_RADIUS_KM=20
RIDER_SEARCH_LIMIT=20
RIDER_CLEANUP_INTERVAL_SECONDS=30
```

After starting the services as described above, verify readiness.

```powershell
Invoke-RestMethod http://localhost:8000/ready
```

## Redis CLI Verification Commands

```powershell
docker compose exec redis redis-cli ping
docker compose exec redis redis-cli ZCARD tomato:riders:geo
docker compose exec redis redis-cli GEOSEARCH tomato:riders:geo FROMLONLAT 77.5946 12.9716 BYRADIUS 5 km ASC WITHDIST
```

## Rider Simulator & Load Testing

```powershell
# Moving rider simulator (100 riders, 5s interval, 120s duration)
python scripts/simulate_riders.py --riders 100 --duration 120 --interval 5

# Offline simulation (20% riders stop sending updates)
python scripts/simulate_riders.py --riders 100 --duration 180 --offline-percent 20

# Location load test
python scripts/location_load_test.py --riders 100 --duration 15 --interval 5 --concurrency 50
```
