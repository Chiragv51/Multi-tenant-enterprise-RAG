from configparser import ConfigParser
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy.engine import make_url

from app.api.v1.health import readiness_check
from app.core.config import Settings
from app.db.check_connection import _sanitize_error_message
from app.db.session import _asyncpg_engine_config, engine, platform_engine
from app.ingestion.storage import StorageService, _BotoS3Adapter
from app.main import app


def test_asyncpg_engine_config_strips_sslmode_for_supabase():
    raw = "postgresql+asyncpg://rag_app.proj:secret@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=require"
    clean_url, connect_args = _asyncpg_engine_config(raw)

    assert "sslmode" not in clean_url
    assert clean_url.endswith("/postgres")
    assert connect_args == {"ssl": "require"}


def test_asyncpg_engine_config_preserves_local_non_ssl():
    raw = "postgresql+asyncpg://rag_app:pw@localhost:5433/rag_enterprise_db"
    clean_url, connect_args = _asyncpg_engine_config(raw)

    assert clean_url == raw
    assert connect_args == {}


def test_storage_service_uses_boto_adapter_when_s3_endpoint_set():
    with (
        patch(
            "app.ingestion.storage.settings.S3_ENDPOINT_URL",
            "https://proj.supabase.co/storage/v1/s3",
        ),
        patch("app.ingestion.storage.settings.S3_ACCESS_KEY_ID", "test-key"),
        patch("app.ingestion.storage.settings.S3_SECRET_ACCESS_KEY", "test-secret"),
        patch("app.ingestion.storage.settings.S3_REGION", "us-east-1"),
        patch("boto3.client") as mock_boto,
    ):
        svc = StorageService()
        client = svc._get_client()
        assert isinstance(client, _BotoS3Adapter)
        mock_boto.assert_called_once()


@pytest.mark.asyncio
async def test_readiness_allows_optional_redis_in_demo_mode():
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=MagicMock())
    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = mock_session
    mock_ctx.__aexit__.return_value = None

    mock_response = MagicMock()
    mock_response.status_code = 200

    with (
        patch("app.api.v1.health.AsyncSessionLocal", return_value=mock_ctx),
        patch(
            "app.api.v1.health.aioredis.from_url",
            side_effect=ConnectionError("redis down"),
        ),
        patch("app.api.v1.health.get_settings") as mock_settings,
    ):
        mock_settings.return_value.REDIS_URL = "rediss://unused"
        mock_settings.return_value.REDIS_REQUIRED = False
        result = await readiness_check(mock_response)

    assert result.status == "ready"
    assert result.postgres == "ok"
    assert result.redis == "optional_unavailable"
    assert mock_response.status_code == 200


def test_alembic_config_preserves_percent_encoded_password():
    # Encoded password representing characters: @ + % # :
    raw_url = (
        "postgresql+asyncpg://postgres.myref:p%40ss%2B%25%23%3A1@"
        "aws-0-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require"
    )
    clean_url, connect_args = _asyncpg_engine_config(raw_url)
    assert connect_args == {"ssl": "require"}

    cfg = AlembicConfig()
    cfg.file_config = ConfigParser()
    cfg.file_config.add_section("alembic")
    cfg.set_main_option("sqlalchemy.url", clean_url.replace("%", "%%"))

    resolved = cfg.get_main_option("sqlalchemy.url")
    assert resolved == clean_url
    parsed = make_url(resolved)
    assert parsed.password == "p@ss+%#:1"


def test_asyncpg_engine_config_normalizes_postgres_and_postgresql_schemes():
    for scheme in ("postgres://", "postgresql://", "postgresql+psycopg2://"):
        raw = f"{scheme}rag_demo_app.proj:pw@aws-0-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require&ssl=true"
        clean, args = _asyncpg_engine_config(raw)
        assert clean.startswith("postgresql+asyncpg://")
        assert "sslmode" not in clean
        assert "ssl=" not in clean
        assert args == {"ssl": "require"}


def test_runtime_engines_do_not_fallback_to_database_url():
    s = Settings(
        DATABASE_URL="postgresql+asyncpg://postgres:migpw@db.example.com:5432/postgres",
        APP_DATABASE_URL="postgresql+asyncpg://rag_demo_app:apppw@db.example.com:5432/postgres",
        PLATFORM_DATABASE_URL="postgresql+asyncpg://rag_demo_platform_admin:platpw@db.example.com:5432/postgres",
    )
    app_url, _ = _asyncpg_engine_config(s.APP_DATABASE_URL)
    plat_url, _ = _asyncpg_engine_config(s.PLATFORM_DATABASE_URL)
    assert make_url(app_url).username == "rag_demo_app"
    assert make_url(plat_url).username == "rag_demo_platform_admin"
    assert engine.url.username != "postgres"
    assert platform_engine.url.username != "postgres"


def test_check_connection_sanitizes_passwords_in_errors():
    raw_err = "failed for postgresql+asyncpg://rag_demo_app:SuperSecret123!@host:5432/postgres"
    sanitized = _sanitize_error_message(raw_err)
    assert "SuperSecret123!" not in sanitized
    assert "rag_demo_app:***@" in sanitized


@pytest.mark.asyncio
async def test_readiness_returns_503_when_postgres_unavailable():
    mock_response = MagicMock()
    mock_response.status_code = 200
    with (
        patch("app.api.v1.health.AsyncSessionLocal", side_effect=OSError("db down")),
        patch(
            "app.api.v1.health.aioredis.from_url",
            side_effect=ConnectionError("redis down"),
        ),
        patch("app.api.v1.health.get_settings") as mock_settings,
    ):
        mock_settings.return_value.REDIS_URL = "rediss://unused"
        mock_settings.return_value.REDIS_REQUIRED = False
        result = await readiness_check(mock_response)
    assert result.status == "not_ready"
    assert result.postgres == "unavailable"
    assert mock_response.status_code == 503


@pytest.mark.asyncio
async def test_auth_token_db_failure_returns_503_with_cors_header():
    from httpx import ASGITransport, AsyncClient

    origin = "https://multitenantenterpriserag.vercel.app"
    with (
        patch("app.db.session.AsyncSessionLocal", side_effect=OSError("db down")),
        patch("app.main.settings.CORS_ORIGINS", origin),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            res = await client.post(
                "/v1/auth/token",
                headers={"Origin": origin},
                json={
                    "tenant": "CityCare",
                    "email": "admin@citycare.org",
                    "password": "x",
                },
            )
    assert res.status_code == 503
    assert res.headers.get("access-control-allow-origin") == origin
    assert "DATABASE_URL" not in res.text


def test_demo_mode_rejects_local_host_and_placeholder_password(monkeypatch):
    for bad_url in (
        "postgresql+asyncpg://rag_app:secret@postgres:5432/rag_enterprise_db",
        "postgresql+asyncpg://rag_app:secret@localhost:5433/rag_enterprise_db",
        "postgresql+asyncpg://rag_demo_app:rag_app_password@aws-0-eu-west-1.pooler.supabase.com:5432/postgres",
    ):
        with pytest.raises(ValueError):
            Settings(APP_ENV="demo", APP_DATABASE_URL=bad_url)

    monkeypatch.setenv(
        "APP_DATABASE_URL",
        "postgresql+asyncpg://rag_demo_app.proj:prod_pw@aws-0-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require",
    )
    monkeypatch.setenv("APP_ENV", "demo")
    cfg = Settings()
    assert "rag_demo_app.proj" in cfg.APP_DATABASE_URL
    assert "@postgres:5432" not in cfg.APP_DATABASE_URL
