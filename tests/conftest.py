import os

import pytest
from fastapi.testclient import TestClient

from app.core.redis import get_redis_client
from app.database import Base, engine
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def test_database():
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL is required; use docker compose run --rm test")
    if (engine.url.host, engine.url.database, os.getenv("REDIS_HOST"), os.getenv("RABBITMQ_HOST")) != (
        "test-db", "tomato_test", "test-redis", "test-rabbitmq"
    ):
        pytest.fail("Tests require the isolated Compose services")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    if os.getenv("REDIS_HOST") == "test-redis":
        get_redis_client().flushdb()
    yield
    if os.getenv("REDIS_HOST") == "test-redis":
        get_redis_client().flushdb()
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def clean_locations(test_database):
    get_redis_client().flushdb()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client
