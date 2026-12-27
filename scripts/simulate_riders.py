import argparse
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor

import httpx


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int(math.ceil((pct / 100.0) * len(sorted_values))) - 1))
    return sorted_values[idx]


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate moving riders sending GPS updates to Tomato")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--offline-percent", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--lat", type=float, default=12.9716)
    parser.add_argument("--lng", type=float, default=77.5946)
    parser.add_argument("--concurrency", type=int, default=50)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    base_url = args.base_url.rstrip("/")

    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        actors_resp = client.post(
            "/api/eval/actors",
            json={
                "riders": args.riders,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": args.lat, "lng": args.lng},
            },
        )
        if actors_resp.status_code != 200:
            raise SystemExit(f"Failed to create evaluation actors: HTTP {actors_resp.status_code}")

        riders = actors_resp.json()["riders"]
        offline_count = int(round(len(riders) * max(0.0, min(100.0, args.offline_percent)) / 100.0))
        offline_indices = set(rng.sample(range(len(riders)), k=offline_count)) if offline_count > 0 else set()

        positions = [
            [
                args.lat + rng.uniform(-0.01, 0.01),
                args.lng + rng.uniform(-0.01, 0.01),
            ]
            for _ in riders
        ]

        latencies_ms: list[float] = []
        success_count = 0
        failure_count = 0

        def send_ping(idx: int) -> tuple[bool, float]:
            rider = riders[idx]
            lat, lng = positions[idx]
            # Realistic gradual movement (~30m per 5s)
            lat = max(-85.0, min(85.0, lat + rng.uniform(-0.0003, 0.0003)))
            lng = max(-180.0, min(180.0, lng + rng.uniform(-0.0003, 0.0003)))
            positions[idx] = [lat, lng]

            t0 = time.perf_counter()
            try:
                resp = client.post(
                    f"/api/riders/{rider['id']}/location",
                    headers={"Authorization": f"Bearer {rider['token']}"},
                    json={"lat": round(lat, 6), "lng": round(lng, 6)},
                )
                elapsed = (time.perf_counter() - t0) * 1000.0
                return resp.status_code == 200, elapsed
            except httpx.RequestError:
                elapsed = (time.perf_counter() - t0) * 1000.0
                return False, elapsed

        end_time = time.monotonic() + args.duration
        tick = 0
        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            while time.monotonic() < end_time:
                tick_start = time.monotonic()
                tick += 1
                active_indices = [
                    i for i in range(len(riders))
                    if not (tick > 1 and i in offline_indices)
                ]
                for ok, elapsed in pool.map(send_ping, active_indices):
                    latencies_ms.append(elapsed)
                    if ok:
                        success_count += 1
                    else:
                        failure_count += 1

                sleep_for = args.interval - (time.monotonic() - tick_start)
                if sleep_for > 0 and time.monotonic() + sleep_for < end_time:
                    time.sleep(sleep_for)
                elif sleep_for > 0:
                    break

    latencies_ms.sort()
    avg_ms = sum(latencies_ms) / len(latencies_ms) if latencies_ms else 0.0
    print(f"Simulation complete: riders={len(riders)}, offline_simulated={len(offline_indices)}, ticks={tick}")
    print(f"Requests: total={success_count + failure_count}, success={success_count}, failed={failure_count}")
    print(
        f"Latency (ms): avg={avg_ms:.2f}, p50={_percentile(latencies_ms, 50):.2f}, "
        f"p95={_percentile(latencies_ms, 95):.2f}, p99={_percentile(latencies_ms, 99):.2f}"
    )


if __name__ == "__main__":
    main()
