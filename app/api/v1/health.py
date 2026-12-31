import asyncio
import logging

import redis.asyncio as aioredis
from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import AsyncSessionLocal

logger = logging.getLogger("api.health")
router = APIRouter(tags=["Health"])


class HealthResponse(BaseModel):
    status: str
    app_name: str
    version: str


class ReadinessResponse(BaseModel):
    status: str
    postgres: str
    redis: str


@router.get("/health", response_model=HealthResponse)
@router.get("/health/live", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    settings = get_settings()
    return HealthResponse(
        status="healthy",
        app_name=settings.APP_NAME,
        version=settings.APP_VERSION,
    )


@router.get("/health/ready", response_model=ReadinessResponse)
async def readiness_check(response: Response) -> ReadinessResponse:
    """Verify PostgreSQL and Redis readiness for traffic (T29)."""
    settings = get_settings()
    pg_status = "ok"
    redis_status = "ok"

    try:
        async with AsyncSessionLocal() as session:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=5.0)
    except Exception as err:
        logger.warning(
            "Readiness PostgreSQL check failed (error_type=%s)", type(err).__name__
        )
        pg_status = "unavailable"

    try:
        client = aioredis.from_url(
            settings.REDIS_URL,
            socket_connect_timeout=3.0,
            socket_timeout=3.0,
        )
        await client.ping()
        await client.aclose()
    except Exception:
        redis_status = (
            "unavailable" if settings.REDIS_REQUIRED else "optional_unavailable"
        )

    redis_ok = redis_status == "ok" or not settings.REDIS_REQUIRED
    overall = "ready" if (pg_status == "ok" and redis_ok) else "not_ready"
    if overall != "ready":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status=overall,
        postgres=pg_status,
        redis=redis_status,
    )
