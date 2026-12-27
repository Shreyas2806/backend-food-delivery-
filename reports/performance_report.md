# Tomato Phase 9 Performance Report

## Baseline

The complete pytest baseline ran successfully in the isolated
`tomato-phase9-test` stack:

- 161 passed
- 0 failed
- 179.08 seconds

No application P50/P95/P99, throughput, dispatch, SSE or infrastructure metrics
were produced by this pytest run. Those metrics are explicitly **NOT TESTED**.

## Unmeasured metrics

The following metrics require a live workload:

- Core API and rider location P50/P95/P99 latency
- Requests per second and HTTP error rate
- Dispatch eligibility-to-offer and assignment latency
- RabbitMQ queue depth and Celery processing latency
- Redis command latency
- SSE connection and event delivery latency
- Database pool usage, lock contention and slow queries
- CPU and memory usage

The repository includes Locust and the public-API simulator to collect these
after live execution in the isolated test environment.
