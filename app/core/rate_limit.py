import math
import hashlib
from starlette.concurrency import run_in_threadpool
from app.core.security import decode_access_token
from app.core.exceptions import AppError
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.config import settings
from app.core.redis import get_redis_client

log = logging.getLogger(__name__)


class DistributedRateLimitMiddleware(BaseHTTPMiddleware):
    """Fixed-window Redis quota shared by every API process."""

    async def dispatch(self, request: Request, call_next):
        if not settings.enable_distributed_rate_limiting:
            return await call_next(request)
        path = request.url.path
        if path in {"/", "/health", "/ready", "/docs", "/openapi.json", "/redoc"}:
            return await call_next(request)

        limit, scope = self._policy(path)
        identity = self._identity(request)
        key = (
            f"tomato:ratelimit:{settings.environment}:{scope}:"
            f"{identity}"
        )
        window_ms = settings.rate_limit_window_seconds * 1000
        script = """
        local count = redis.call("INCR", KEYS[1])
        if count == 1 then
            redis.call("PEXPIRE", KEYS[1], ARGV[1])
        end
        local ttl = redis.call("PTTL", KEYS[1])
        if count > tonumber(ARGV[2]) then
            return {0, count, ttl}
        end
        return {1, count, ttl}
        """
        try:
            allowed, count, ttl = await run_in_threadpool(get_redis_client().eval,
                script, 1, key, window_ms, limit
            )
        except Exception as exc:
            # Security-sensitive endpoints must remain fail-open only until Redis
            # recovery; broad denial would make a Redis outage an API outage.
            log.warning("rate_limit_dependency_failure scope=%s error=%s",
                        scope, type(exc).__name__)
            return await call_next(request)

        remaining = max(limit - int(count), 0)
        response = await call_next(request) if allowed else JSONResponse(
            status_code=429,
            headers={"Retry-After": str(max(math.ceil(ttl / 1000), 1))},
            content={"error": {"code": "RATE_LIMITED", "message": "Too many requests"}},
        )
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(max(math.ceil(ttl / 1000), 1))
        return response

    @staticmethod
    def _policy(path: str) -> tuple[int, str]:
        if path == "/api/payments/webhook":
            return settings.rate_limit_webhook_per_minute, "webhook"
        if path in ("/api/auth/login", "/api/auth/register"):
            return settings.rate_limit_auth_per_minute, "auth"
        if path.startswith("/api/orders") and path == "/api/orders":
            return settings.rate_limit_order_per_minute, "orders"
        if "/location" in path:
            return settings.rate_limit_location_per_minute, "location"
        if path.startswith("/api/support"):
            return settings.rate_limit_support_per_minute, "support"
        return settings.rate_limit_general_per_minute, "general"

    @staticmethod
    def _identity(request: Request) -> str:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer ") and authorization[7:].strip():
            token = authorization[7:].strip()
            try:
                subject = decode_access_token(token)["sub"]
                return "user-" + hashlib.sha256(subject.encode()).hexdigest()[:24]
            except (AppError, AttributeError):
                pass
        client = request.client.host if request.client else "unknown"
        return hashlib.sha256(client.encode("utf-8")).hexdigest()[:24]
