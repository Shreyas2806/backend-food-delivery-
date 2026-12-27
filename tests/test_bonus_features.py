from app.core.config import settings
from app.services.bonus_features import (
    batch_is_feasible,
    geographical_zone,
    surge_level,
    surge_pressure,
)
from app.core.redis import get_redis_client


def test_geographical_zone_is_deterministic():
    assert geographical_zone(12.9716, 77.5946) == geographical_zone(12.9720, 77.5948)


def test_surge_pressure_and_levels():
    assert surge_pressure(100, 20) == 5
    assert surge_level(100, 20) == "CRITICAL"
    assert surge_level(10, 30) == "NORMAL"


def test_nearby_compatible_batch_is_feasible():
    assert batch_is_feasible(
        (12.9716, 77.5946),
        (12.9816, 77.6046),
        (12.9720, 77.5948),
        (12.9820, 77.6050),
        same_restaurant=True,
        added_delay_minutes=5,
    )


def test_incompatible_batch_is_rejected():
    assert not batch_is_feasible(
        (12.9716, 77.5946),
        (12.9816, 77.6046),
        (13.0716, 77.6946),
        (13.0816, 77.7046),
        same_restaurant=False,
        added_delay_minutes=5,
    )


def test_distributed_rate_limiter_enforces_shared_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "enable_distributed_rate_limiting", True)
    monkeypatch.setattr(settings, "rate_limit_auth_per_minute", 2)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 60)
    get_redis_client().delete("tomato:ratelimit:test:auth")
    headers = {"Authorization": "Bearer test-distributed-rate-limit-token"}

    first = client.post("/api/auth/login", headers=headers, json={
        "email": "missing@example.com",
        "password": "WrongPassword123",
    })
    second = client.post("/api/auth/login", headers=headers, json={
        "email": "missing@example.com",
        "password": "WrongPassword123",
    })
    third = client.post("/api/auth/login", headers=headers, json={
        "email": "missing@example.com",
        "password": "WrongPassword123",
    })

    assert first.status_code in {401, 403}
    assert second.status_code in {401, 403}
    assert third.status_code == 429
