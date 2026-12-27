import os

from fastapi.testclient import TestClient

from app.core.config import settings


def test_evaluation_actor_contract(client: TestClient):
    response = client.post("/api/eval/actors", json={
        "riders": 2,
        "restaurants": 2,
        "customers": 3,
        "near": {"lat": 12.9716, "lng": 77.5946},
        "rider_capacity": 4,
    })
    assert response.status_code == 200
    body = response.json()
    assert len(body["riders"]) == 2
    assert len(body["restaurants"]) == 2
    assert len(body["customers"]) == 3
    assert all(actor["capacity"] == 4 for actor in body["riders"])
    assert all("rider_id" not in actor for actor in body["riders"])


def test_evaluation_validation_and_disabled(client: TestClient, monkeypatch):
    assert client.post("/api/eval/actors", json={
        "riders": -1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 12.9716, "lng": 77.5946},
    }).status_code == 422
    assert client.post("/api/eval/actors", json={
        "riders": 1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 91, "lng": 77.5946},
    }).status_code == 422

    monkeypatch.setattr(settings, "enable_eval_endpoints", False)
    disabled_response = client.post("/api/eval/actors", json={
        "riders": 1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 12.9716, "lng": 77.5946},
    })
    assert disabled_response.status_code == 404
