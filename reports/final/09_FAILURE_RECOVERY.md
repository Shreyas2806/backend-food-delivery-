# Failure recovery results

All restarts targeted the disposable tb729 test stack, after its 300-order run. Recovery checks used independent read-only transactions. No development resources were stopped.

Scenario | Observed
---|---
Redis stopped during GPS updates | 61 HTTP 200, 49 quota 429, one 503, one transport interruption. Final readiness 200. All invariant counts zero.
PostgreSQL stopped during readiness traffic | 114 healthy, three 503, final 200. All invariant counts zero.
API restarted during requests | 99 healthy responses, 17 transport interruptions. Final readiness 200. All invariant counts zero.
RabbitMQ down at READY | 300 delivered plus one READY observed while down. After restart the pending order received an offer and was delivered. Final count 301 delivered. All invariant counts zero.
Worker crash before and after commit | Existing real broker tests kill a separate worker at each commit hook and verify redelivery produces one offer and consistent capacity.
Provider unavailable | Injected timeout, connection failure and invalid response leave a verified READY fallback. Real provider test was separate. No remote provider outage was induced.

The overlapping TestClient lifetimes exposed a separate local race. One application shutdown could disconnect Redis while another published a post-commit status. The shared sync pool now tracks active lifespans under a lock and closes after the last one releases it. The status transaction remains authoritative.

Readiness interruption is expected. The PostgreSQL and API probes exercised dependency health and availability, not every possible in-flight business mutation. The accelerated GPS probe includes quota rejections and is not a normal rider-rate benchmark.
