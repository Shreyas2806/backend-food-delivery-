import os

from anyio import CapacityLimiter
from anyio.lowlevel import RunVar
from fastapi import Depends
from sqlalchemy import URL, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


def get_database_url():
    test_database_url = os.getenv("TEST_DATABASE_URL")
    if test_database_url:
        return test_database_url
    return URL.create(
        "postgresql+psycopg",
        username=settings.postgres_user,
        password=settings.postgres_password,
        host=settings.db_host,
        port=settings.db_port,
        database=settings.postgres_db,
    )


url = get_database_url()

engine = create_engine(
    url,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    connect_args={"connect_timeout": 3},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


# Wait for pool capacity before a synchronous auth dependency checks out a
# connection. Otherwise a burst can occupy every thread waiting for the pool
# while authenticated requests cannot enter their routes to release connections.
_request_slots = RunVar[CapacityLimiter]("tomato_db_slots")


async def reserve_request_slot():
    limiter = _request_slots.get(None)
    if limiter is None:
        limiter = CapacityLimiter(24)  # Keep six connections for webhooks and readiness.
        _request_slots.set(limiter)
    async with limiter:
        yield


def get_db(_slot=Depends(reserve_request_slot)):
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def check_database() -> bool:
    with engine.connect() as connection:
        return connection.scalar(text("SELECT 1")) == 1
