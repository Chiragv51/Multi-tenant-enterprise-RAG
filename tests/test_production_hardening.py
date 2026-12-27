"""tests/test_production_hardening.py — Sprint 5 (T26, T28, T29) production hardening tests."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from httpx import ASGITransport, AsyncClient
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.core.config import Settings


def test_t26_config_parses_allowed_hosts_and_cors_origins():
    s = Settings(
        ALLOWED_HOSTS="api.medinsure.local, localhost",
        CORS_ORIGINS="https://app.medinsure.local, https://admin.medinsure.local",
    )
    assert s.allowed_hosts_list == ["api.medinsure.local", "localhost"]
    assert s.cors_origins_list == [
        "https://app.medinsure.local",
        "https://admin.medinsure.local",
    ]


@pytest.mark.asyncio
async def test_t26_trusted_host_and_cors_enforcement():
    test_app = FastAPI()
    test_app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["api.medinsure.local", "localhost"]
    )
    test_app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://app.medinsure.local"],
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization"],
    )

    @test_app.get("/ping")
    async def ping():
        return {"ok": True}

    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url="http://localhost"
    ) as client:
        ok = await client.get(
            "/ping", headers={"Origin": "https://app.medinsure.local"}
        )
        assert ok.status_code == 200
        assert (
            ok.headers.get("access-control-allow-origin")
            == "https://app.medinsure.local"
        )

        bad_host = await client.get("/ping", headers={"Host": "evil.attacker.com"})
        assert bad_host.status_code == 400

        bad_origin = await client.get(
            "/ping", headers={"Origin": "https://evil.attacker.com"}
        )
        assert bad_origin.headers.get("access-control-allow-origin") is None
