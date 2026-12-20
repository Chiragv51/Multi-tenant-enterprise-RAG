"""app/api/v1/usage.py — Tenant usage & cost reporting endpoint (T17)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_tenant_admin
from app.core.tenant import TenantContext
from app.db.models import UsageEvent
from app.db.session import get_current_tenant_db

router = APIRouter(prefix="", tags=["Usage"])


class UsageSummaryResponse(BaseModel):
    tenant_id: str
    days: int
    total_queries: int
    total_query_tokens: int
    total_answer_tokens: int
    total_cost_usd: float
    avg_latency_ms: float


@router.get("/usage", response_model=UsageSummaryResponse)
async def get_tenant_usage(
    days: int = Query(default=30, ge=1, le=365),
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> UsageSummaryResponse:
    """Return aggregated query, token, cost, and latency metrics for the current tenant."""
    since = datetime.now(UTC) - timedelta(days=days)
    stmt = select(
        func.count(UsageEvent.id),
        func.coalesce(func.sum(UsageEvent.query_tokens), 0),
        func.coalesce(func.sum(UsageEvent.answer_tokens), 0),
        func.coalesce(func.sum(UsageEvent.cost), 0.0),
        func.coalesce(func.avg(UsageEvent.latency_ms), 0.0),
    ).where(
        UsageEvent.tenant_id == ctx.tenant_id,
        UsageEvent.created_at >= since,
    )
    row = (await session.execute(stmt)).one()
    return UsageSummaryResponse(
        tenant_id=str(ctx.tenant_id),
        days=days,
        total_queries=int(row[0] or 0),
        total_query_tokens=int(row[1] or 0),
        total_answer_tokens=int(row[2] or 0),
        total_cost_usd=round(float(row[3] or 0.0), 6),
        avg_latency_ms=round(float(row[4] or 0.0), 2),
    )
