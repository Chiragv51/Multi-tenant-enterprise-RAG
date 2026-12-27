"""tests/api/test_t17_t18_platform.py — Unit & API tests for Rate Limiting, Usage, and Observability (T17, T18)."""

from __future__ import annotations

import json
import logging
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.api.v1.usage import get_tenant_usage
from app.core.rate_limit import RateLimiter
from app.core.tenant import TenantContext
from app.main import app
from app.observability.logging import StructuredJsonFormatter


@pytest.mark.asyncio
async def test_t17_rate_limiter_enforces_user_and_tenant_limits():
    rl = RateLimiter()
    rl._get_client = lambda: None
    tenant_id = uuid.uuid4()
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()

    with patch("app.core.rate_limit.time.time", return_value=1700000005.0):
        # User A can make 2 requests with user_limit=2
        await rl.check_limit(tenant_id, user_a, tenant_limit=5, user_limit=2)
        await rl.check_limit(tenant_id, user_a, tenant_limit=5, user_limit=2)

        with pytest.raises(HTTPException) as exc:
            await rl.check_limit(tenant_id, user_a, tenant_limit=5, user_limit=2)
        assert exc.value.status_code == 429

        # User B in same tenant is still allowed (up to tenant_limit)
        await rl.check_limit(tenant_id, user_b, tenant_limit=5, user_limit=2)

        # Tenant B is completely independent
        other_tenant = uuid.uuid4()
        await rl.check_limit(other_tenant, user_a, tenant_limit=5, user_limit=2)


@pytest.mark.asyncio
async def test_t17_usage_endpoint_returns_aggregated_metrics():
    tenant_id = uuid.uuid4()
    ctx = TenantContext(
        tenant_id=tenant_id,
        user_id=uuid.uuid4(),
        role="tenant_admin",
        groups=[],
        principal_type="user",
    )
    mock_result = MagicMock()
    mock_result.one.return_value = (12, 4800, 1200, 0.015, 142.5)
    mock_session = MagicMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    summary = await get_tenant_usage(days=30, ctx=ctx, session=mock_session)
    assert summary.tenant_id == str(tenant_id)
    assert summary.total_queries == 12
    assert summary.total_query_tokens == 4800
    assert summary.total_answer_tokens == 1200
    assert summary.total_cost_usd == 0.015
    assert summary.avg_latency_ms == 142.5


@pytest.mark.asyncio
async def test_t18_metrics_endpoint_and_request_id_header():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        resp = await client.get("/metrics", headers={"X-Request-ID": "corr-12345"})
        assert resp.status_code == 200
        assert resp.headers.get("X-Request-ID") == "corr-12345"
        assert "rag_http_requests_total" in resp.text


def test_t18_structured_json_formatter_includes_correlation_fields():
    formatter = StructuredJsonFormatter()
    record = logging.LogRecord(
        name="api.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="http_request",
        args=(),
        exc_info=None,
    )
    record.request_id = "req-abc"
    record.tenant_id = "tenant-xyz"
    record.duration_ms = 12.34
    parsed = json.loads(formatter.format(record))
    assert parsed["request_id"] == "req-abc"
    assert parsed["tenant_id"] == "tenant-xyz"
    assert parsed["duration_ms"] == 12.34
    assert parsed["message"] == "http_request"
