from configparser import ConfigParser
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy.engine import make_url

from app.api.v1.health import readiness_check
from app.db.session import _asyncpg_engine_config
from app.ingestion.storage import StorageService, _BotoS3Adapter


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
