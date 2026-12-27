import argparse
import math
import random
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int(math.ceil((pct / 100.0) * len(sorted_values))) - 1))
    return sorted_values[idx]


def main() -> None:
    parser = argparse.ArgumentParser(description="Load test POST /api/riders/{id}/location")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--duration", type=int, default=15)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--base-url", default="http://localhost:8000")
    args = parser.parse_args()

    rng = random.Random(123)
    base_url = args.base_url.rstrip("/")

    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        actors_resp = client.post(
            "/api/eval/actors",
            json={
                "riders": args.riders,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 12.9716, "lng": 77.5946},
            },
        )
        if actors_resp.status_code != 200:
            raise SystemExit(f"Failed to create evaluation actors: HTTP {actors_resp.status_code}")
        riders = actors_resp.json()["riders"]

        latencies_ms: list[float] = []
        status_counts: Counter[str] = Counter()
        connection_errors = 0

        def send_update(rider: dict) -> tuple[str, float]:
            lat = 12.9716 + rng.uniform(-0.02, 0.02)
            lng = 77.5946 + rng.uniform(-0.02, 0.02)
            t0 = time.perf_counter()
            try:
                resp = client.post(
                    f"/api/riders/{rider['id']}/location",
                    headers={"Authorization": f"Bearer {rider['token']}"},
                    json={"lat": round(lat, 6), "lng": round(lng, 6)},
                )
                elapsed = (time.perf_counter() - t0) * 1000.0
                return str(resp.status_code), elapsed
            except httpx.RequestError:
                elapsed = (time.perf_counter() - t0) * 1000.0
                return "CONN_ERROR", elapsed

        started = time.monotonic()
        end_time = started + args.duration
        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            while time.monotonic() < end_time:
                tick_start = time.monotonic()
                for code, elapsed in pool.map(send_update, riders):
                    latencies_ms.append(elapsed)
                    status_counts[code] += 1
                    if code == "CONN_ERROR":
                        connection_errors += 1
                sleep_for = args.interval - (time.monotonic() - tick_start)
                if sleep_for > 0 and time.monotonic() + sleep_for < end_time:
                    time.sleep(sleep_for)
                elif sleep_for > 0:
                    break

        total_duration = max(0.001, time.monotonic() - started)

    latencies_ms.sort()
    total_reqs = len(latencies_ms)
    success = status_counts.get("200", 0)
    failed = total_reqs - success
    avg_ms = sum(latencies_ms) / total_reqs if total_reqs else 0.0

    print(f"Load Test Summary (riders={args.riders}, duration={total_duration:.2f}s, concurrency={args.concurrency})")
    print(f"Total={total_reqs}, Success={success}, Failed={failed}, RPS={total_reqs / total_duration:.2f}")
    print(
        f"Latency (ms): avg={avg_ms:.2f}, p50={_percentile(latencies_ms, 50):.2f}, "
        f"p95={_percentile(latencies_ms, 95):.2f}, p99={_percentile(latencies_ms, 99):.2f}"
    )
    print(f"Connection errors={connection_errors}, HTTP statuses={dict(status_counts)}")


if __name__ == "__main__":
    main()
