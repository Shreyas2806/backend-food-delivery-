import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from redis.exceptions import RedisError

from app.core.exceptions import AppError
from app.core.config import settings
from app.core.redis import check_redis, release_redis, acquire_redis
from app.database import check_database
from app.core.llm_client import create_client
from app.routes.operations import router as operations_router
from app.routes.support import router as support_router
from app.routes.auth import router as auth_router
from app.routes.dispatch import router as dispatch_router
from app.routes.evaluation import router as evaluation_router
from app.routes.locations import router as locations_router
from app.routes.menu import router as menu_router
from app.routes.offers import router as offers_router
from app.routes.orders import router as orders_router
from app.routes.payments import router as payments_router
from app.realtime.connection_manager import TrackingHub
from app.routes.tracking import router as tracking_router
from app.services.tracking_service import TrackingReader
from app.routes.users import router as users_router
from app.core.metrics import RequestMetrics, metric
from app.core.rate_limit import DistributedRateLimitMiddleware


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.service_role != "api":
        raise RuntimeError("API process requires API credentials")
    logging.basicConfig(level=logging.INFO)
    acquire_redis()
    llm = _app.state.llm = create_client()
    hub = TrackingHub()
    _app.state.tracking_hub = hub
    _app.state.tracking_reader = TrackingReader()
    try:
        yield
    finally:
        await hub.close()
        release_redis()
        if llm is not None:
            await llm.close()


app = FastAPI(
    title="Tomato API",
    version="0.8.0",
    description="Tomato Phase 8 - grounded customer support, delay monitoring and live tracking",
    lifespan=lifespan,
)

app.add_middleware(DistributedRateLimitMiddleware)
app.add_middleware(RequestMetrics)


def error_response(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return error_response(exc.code, exc.message, exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    if request.url.path == "/api/support/ask":
        if any(item["loc"][-1:] == ("order_id",) for item in exc.errors()):
            return error_response("INVALID_ORDER_ID", "A valid order UUID is required", 422)
        return error_response("INVALID_QUESTION", "Invalid support request", 422)
    return error_response("VALIDATION_ERROR", "Request validation failed", 422)


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
    return error_response(code, message, exc.status_code)


@app.exception_handler(RedisError)
async def redis_error_handler(request: Request, exc: RedisError):
    return error_response("REDIS_UNAVAILABLE", "Location service is temporarily unavailable", 503)


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, exc: SQLAlchemyError):
    return error_response("DATABASE_ERROR", "Database operation failed", 503)


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception):
    return error_response("INTERNAL_ERROR", "An unexpected error occurred", 500)


app.include_router(auth_router)
app.include_router(users_router)
app.include_router(menu_router)
app.include_router(orders_router)
app.include_router(tracking_router)
app.include_router(payments_router)
app.include_router(locations_router)
app.include_router(offers_router)
app.include_router(dispatch_router)
app.include_router(evaluation_router)
app.include_router(support_router)
app.include_router(operations_router)


@app.get("/health", tags=["Health"])
def health():
    """Confirm that the API can answer requests."""
    return {"status": "ok"}


@app.get("/ready", tags=["Health"], responses={503: {"description": "Database or Redis unavailable"}})
def ready():
    """Check whether the API can execute queries against PostgreSQL and ping Redis."""
    db_ok = False
    try:
        db_ok = check_database()
    except SQLAlchemyError:
        db_ok = False

    redis_ok = check_redis()
    metric('dependencies', database=db_ok, redis=redis_ok)
    if db_ok and redis_ok:
        return {"status": "ready", "database": "connected", "redis": "connected"}

    if not db_ok:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "DB_UNAVAILABLE", "message": "Database unavailable"}},
        )
    return JSONResponse(
        status_code=503,
        content={"error": {"code": "REDIS_UNAVAILABLE", "message": "Redis unavailable"}},
    )


@app.get("/", tags=["Health"], include_in_schema=False)
def root():
    return {"message": "Tomato API is running"}
