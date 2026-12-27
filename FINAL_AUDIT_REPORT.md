# Tomato Final Audit Report

Execution date: 2026-12-27

## 1. Executive Result

The Tomato backend implementation is substantially complete and passed complete
isolated pytest regression with both bonus-feature modes. Live 300-order
baseline, all-feature, batching-only and surge-only workloads were executed.
The project is **conditionally production-ready**: application correctness,
concurrency, isolation and recovery evidence are strong, but this host could not
produce a valid post-optimization 300-order result because Docker Desktop became
API-unreachable during the final run.

No development `.env`, credentials, databases or volumes were modified.

## 2. Phase Status

| Phase | Status | Evidence |
| --- | --- | --- |
| Phase 2 database and authentication | IMPLEMENTED AND VERIFIED | Complete auth and database suites |
| Phase 3 orders and menu | IMPLEMENTED AND VERIFIED | Complete order/menu suites |
| Phase 4 payments | IMPLEMENTED AND VERIFIED | Signed webhook, replay and concurrency suites |
| Phase 5 rider locations | IMPLEMENTED AND VERIFIED | Location, offline and concurrency suites |
| Phase 6 dispatch | IMPLEMENTED AND VERIFIED | 300-order live workload and dispatch suites |
| Phase 7 tracking | IMPLEMENTED AND VERIFIED | Tracking, SSE, reconnection and ETA suites |
| Phase 8 AI support | IMPLEMENTED AND VERIFIED in mock/integration mode | Live provider report separately recorded |
| Phase 9 testing and performance | IMPLEMENTED AND VERIFIED partially | Full suites and live workloads pass; a valid post-opt soak is pending due Docker API instability |
| Phase 11 bonus features | IMPLEMENTED AND VERIFIED | Batching, surge and distributed quota suites plus live workloads |

## 3. Test Results

### Complete isolated regressions

| Mode | Passed | Failed | Skipped | Warnings | Duration | Coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| All bonus features disabled | 184 | 0 | 1 | 1 | 226.99 s | 92% |
| All bonus features enabled | 184 | 0 | 1 | 1 | 229.67 s | 92% |

The focused post-optimization dispatch/bonus run passed **20 tests**.

## 4. Live 300-Order Results

| Configuration | Mean assignment | P95 assignment | Delivered | Capacity violations | Duplicate assignments | HTTP errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Flags off | 3.545 s | 5.204 s | 300/300 | 0 | 0 | 0 |
| Batching only | 3.842 s | 5.822 s | 300/300 | 0 | 0 | 0 |
| Surge only | 4.056 s | 7.000 s | 300/300 | 0 | 0 | 0 |
| All flags on, prior implementation | 4.090 s | 9.828 s | 300/300 | 0 | 0 | 0 |

The earlier repository benchmark also recorded 7.260 s flags-off P95 and
9.921 s all-on P95. Its all-on P95 increase was 2.661 s. In the new controlled
three-stack comparison, the all-on P95 increase was 4.624 s versus flags-off.

## 5. Optimization

The measured isolated feature runs show:

- Batching caused a modest P95 increase (5.822 s from 5.204 s).
- Surge caused a larger increase (7.000 s from 5.204 s).
- The prior all-on result was 9.828 s.

The optimization changed surge ranking to use a 500 ms in-process advisory
demand snapshot. Rider GEO positions and live capacity/supply checks remain
mandatory and fresh. Final rider reservation still rechecks PostgreSQL row state,
availability, rider presence and capacity.

This is a 500 ms advisory cache, not a cached assignment decision. The cache
does not bypass the SQL locks or Redis presence checks.

The attempted post-optimization live run was invalid: the simulator recorded
218 connection errors, 7 remote protocol errors and 1 database 503. Docker
Desktop returned API errors during subsequent inspection. Therefore no
post-optimization P95 value is fabricated.

## 6. Bonus Feature Verification

| Feature | Status |
| --- | --- |
| Intelligent order batching | IMPLEMENTED AND VERIFIED |
| Surge-aware dispatch | IMPLEMENTED AND VERIFIED |
| Distributed Redis rate limiting | IMPLEMENTED AND VERIFIED |
| Independent rider accept/reject | IMPLEMENTED AND VERIFIED |
| Rider capacity enforcement | IMPLEMENTED AND VERIFIED |
| Concurrent assignment | IMPLEMENTED AND VERIFIED |
| Multi-instance shared quota | IMPLEMENTED AND VERIFIED |
| Redis shared-pool shutdown race fix | IMPLEMENTED AND VERIFIED |

## 7. Payment and Lifecycle Verification

- `payment.failed` remains rejected with HTTP 400.
- Rejected failed-payment events cannot change a successfully paid order.
- Payment success replay, amount mismatch and conflict behavior passed.
- Concurrent successful/failed event races preserve payment success.
- No invalid order state transitions were observed in suites or live workloads.
- 300-order live data had 300 paid, 300 delivered, zero duplicate assignments
  and zero capacity violations.

## 8. Security and Concurrency

Verified by isolated pytest:

- Authentication and authorization.
- Customer, rider and restaurant resource isolation.
- Signed webhook validation.
- Concurrent payments and dispatch.
- Concurrent offer accept/reject/expire.
- Outbox deduplication and worker recovery.
- SSE ownership and reconnection.
- Live tracking authorization.
- SQL and Redis invariant checks.

## 9. Service Recovery

Existing isolated recovery evidence includes:

- Redis outage during GPS updates: readiness recovered, invariant counts zero.
- PostgreSQL outage during readiness: readiness recovered, invariant counts zero.
- API restart during requests: final readiness recovered, invariant counts zero.
- RabbitMQ outage at READY: pending order delivered after restart.
- Worker crash before/after commit: real broker tests preserved one offer and
  consistent capacity.
- Redis lifespan overlap: shared sync pool closes only after the last lifespan
  releases it.

The final Docker-API failure prevented an additional live dependency soak.
It was not evidence of a backend service-recovery defect.

## 10. AI Verification

Mock and fallback AI support tests passed. Existing live NVIDIA verification
used the temporary model `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` and
reported seven successful grounded tool-backed questions. No real provider key
was placed in the repository or `.env`. Provider availability remains an external
runtime configuration requirement.

## 11. Requirement Classification

| Requirement area | Classification |
| --- | --- |
| Authentication and roles | IMPLEMENTED AND VERIFIED |
| Orders and idempotency | IMPLEMENTED AND VERIFIED |
| Restaurant lifecycle | IMPLEMENTED AND VERIFIED |
| Payment webhook contract | IMPLEMENTED AND VERIFIED |
| Rider location and availability | IMPLEMENTED AND VERIFIED |
| Rider assignment and capacity | IMPLEMENTED AND VERIFIED |
| Live tracking and ETA | IMPLEMENTED AND VERIFIED |
| Notifications/outbox | IMPLEMENTED AND VERIFIED |
| AI customer support | IMPLEMENTED AND VERIFIED with mock; live provider separately verified |
| Cancellation | IMPLEMENTED AND VERIFIED |
| Concurrency invariants | IMPLEMENTED AND VERIFIED |
| Service recovery | IMPLEMENTED AND VERIFIED in isolated recovery tests |
| Redis shutdown race | IMPLEMENTED AND VERIFIED |
| Order batching | IMPLEMENTED AND VERIFIED |
| Surge-aware dispatch | IMPLEMENTED AND VERIFIED |
| Distributed rate limiting | IMPLEMENTED AND VERIFIED |
| Soak test / continuous 15-minute run | IMPLEMENTED BUT NOT VERIFIED in this final session |
| Post-optimization live P95 | PARTIALLY IMPLEMENTED; code changed, valid live result not obtained |
| Production cloud deployment | NOT IMPLEMENTED; conditional local readiness only |

## 12. Modified Files

The current audit session modified:

- `app/services/dispatch_ranking.py`: added a bounded advisory surge-demand snapshot.
- `FINAL_AUDIT_REPORT.md`: added this final audit.

No `.env`, database credentials, API keys or development database files were
modified.

The workspace is not a Git repository, so no Git diff was available.

## 13. Remaining Limitations

- No continuous 15-minute Locust soak completed in this session.
- No valid post-optimization live 300-order result exists.
- Real NVIDIA provider verification depends on a valid runtime credential.
- No coverage target is defined as a required production threshold.
- Docker Desktop became unavailable during the final live workload and did not
  permit a clean teardown/diagnostic log capture.
- Production TLS, secret storage, external Redis/SQL, and cloud deployment
  remain deployment environment responsibilities.

## 14. Production Readiness

Assessment: **conditionally production-ready for isolated/backend deployment**.

The implementation passes complete correctness and concurrency suites in both
feature modes and three 300-order live configurations. Before cloud production:

1. Use a healthy, uncontended Docker or staging host.
2. Run repeated 300-order and 15-minute soak tests.
3. Confirm post-optimization P95 and resource limits.
4. Use production credentials and disable evaluation endpoints.
5. Verify Redis, PostgreSQL, RabbitMQ, AI provider and worker restart procedures.

## 15. Exact Verification Commands

From `D:\tomato`:

```powershell
$project = "tomato-audit-off-" + [guid]::NewGuid().ToString("N").Substring(0,8)
docker compose -p $project -f compose.test.yaml build test-api test-worker
docker compose -p $project -f compose.test.yaml up -d --wait test-db test-redis test-rabbitmq
docker compose -p $project -f compose.test.yaml run --rm --no-deps -T `
  -e BENCH_BATCH=false -e BENCH_SURGE=false -e BENCH_LIMIT=false `
  test-api pytest -q -p no:cacheprovider --cov=app
docker compose -p $project -f compose.test.yaml stop

$project = "tomato-audit-on-" + [guid]::NewGuid().ToString("N").Substring(0,8)
docker compose -p $project -f compose.test.yaml build test-api test-worker
docker compose -p $project -f compose.test.yaml up -d --wait test-db test-redis test-rabbitmq
docker compose -p $project -f compose.test.yaml run --rm --no-deps -T `
  -e BENCH_BATCH=true -e BENCH_SURGE=true -e BENCH_LIMIT=true `
  test-api pytest -q -p no:cacheprovider --cov=app
docker compose -p $project -f compose.test.yaml stop

$project = "tomato-live-" + (Get-Date -Format "yyyyMMddHHmmss")
$stack = @("-p", $project, "-f", "compose.yaml", "-f", "compose.evaluation.yaml")
docker compose @stack build
docker compose @stack up -d --wait db redis rabbitmq
docker compose @stack run --rm --no-deps api alembic upgrade head
docker compose @stack up -d --wait api outbox-worker celery-worker celery-beat location-cleanup
docker compose @stack run --rm --no-deps --entrypoint python simulator `
  scripts/simulate_dispatch.py --duration 120 --drain 90 --orders 300 `
  --riders 100 --restaurants 10 --customers 300 --capacity 2 --seed 42
docker compose @stack stop
```
