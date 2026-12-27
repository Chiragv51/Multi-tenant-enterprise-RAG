"""app/core/rate_limit.py — Per-tenant and per-user Redis token-bucket rate limiter (T17)."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

import redis.asyncio as aioredis
from fastapi import Depends, HTTPException, Request, status

from app.core.config import get_settings
from app.core.dependencies import require_authenticated_user
from app.core.tenant import TenantContext
from app.observability.metrics import RATE_LIMITED_TOTAL

logger = logging.getLogger("core.rate_limit")
settings = get_settings()


class RateLimiter:
    """Sliding-window / fixed-minute-bucket rate limiter backed by Redis with in-memory fallback."""

    def __init__(self, redis_url: str | None = None) -> None:
        self._redis_url = redis_url or settings.REDIS_URL
        self._client: aioredis.Redis | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._memory_buckets: dict[str, tuple[int, int]] = {}

    def _get_client(self) -> aioredis.Redis | None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if self._client is None or (
            self._loop is not None and self._loop is not running_loop
        ):
            self._client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            self._loop = running_loop
        return self._client

    async def _increment_bucket(self, key: str, window_seconds: int = 60) -> int:
        client = self._get_client()
        if client is not None:
            try:
                count = await client.incr(key)
                if count == 1:
                    await client.expire(key, window_seconds)
                return int(count)
            except Exception as err:
                logger.debug("Redis rate-limit fallback to memory: %s", err)

        now_bucket = int(time.time() // window_seconds)
        prev_bucket, prev_count = self._memory_buckets.get(key, (now_bucket, 0))
        if prev_bucket != now_bucket:
            new_count = 1
        else:
            new_count = prev_count + 1
        self._memory_buckets[key] = (now_bucket, new_count)
        return new_count

    async def check_limit(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        tenant_limit: int | None = None,
        user_limit: int | None = None,
    ) -> None:
        t_limit = tenant_limit or settings.RATE_LIMIT_TENANT_PER_MIN
        u_limit = user_limit or settings.RATE_LIMIT_USER_PER_MIN
        minute_slot = int(time.time() // 60)

        t_key = f"rag:rl:tenant:{tenant_id}:{minute_slot}"
        t_count = await self._increment_bucket(t_key, 60)
        if t_count > t_limit:
            RATE_LIMITED_TOTAL.labels(scope="tenant").inc()
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Tenant rate limit exceeded ({t_limit} req/min).",
                headers={"Retry-After": "60"},
            )

        if user_id is not None:
            u_key = f"rag:rl:user:{tenant_id}:{user_id}:{minute_slot}"
            u_count = await self._increment_bucket(u_key, 60)
            if u_count > u_limit:
                RATE_LIMITED_TOTAL.labels(scope="user").inc()
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"User rate limit exceeded ({u_limit} req/min).",
                    headers={"Retry-After": "60"},
                )


rate_limiter = RateLimiter()


async def enforce_rate_limit(
    request: Request,
    ctx: TenantContext = Depends(require_authenticated_user),
) -> TenantContext:
    """FastAPI dependency enforcing per-tenant and per-user rate limits."""
    await rate_limiter.check_limit(tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    return ctx
