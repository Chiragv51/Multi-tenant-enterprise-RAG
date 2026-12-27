import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings, get_settings
from app.db.models import Chunk, Document, DocumentStatus
from app.db.session import (
    AsyncPlatformSessionLocal,
    AsyncSessionLocal,
    _asyncpg_engine_config,
    set_tenant_context,
)


def test_demo_mode_rejects_postgres_superuser_in_app_database_url():
    with pytest.raises(ValueError, match="non-superuser, NOBYPASSRLS"):
        Settings(
            APP_ENV="demo",
            APP_DATABASE_URL="postgresql+asyncpg://postgres.projref:secret@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=require",
        )


def test_demo_mode_accepts_supabase_pooler_custom_rag_app_role():
    cfg = Settings(
        APP_ENV="demo",
        APP_DATABASE_URL="postgresql+asyncpg://rag_app.projref:secret@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=require",
    )
    assert cfg.APP_ENV == "demo"


@pytest.mark.asyncio
async def test_custom_roles_are_non_superuser_and_nobypassrls():
    async with AsyncSessionLocal() as session:
        res = await session.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('rag_app', 'rag_platform_admin') ORDER BY rolname"
            )
        )
        rows = {r[0]: (r[1], r[2]) for r in res.all()}
        assert rows["rag_app"] == (False, False)
        assert rows["rag_platform_admin"] == (False, False)


@pytest.mark.asyncio
async def test_rag_app_enforces_rls_and_tenant_isolation():
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    doc_a = uuid.uuid4()

    # Provision two tenants via platform_admin role (verifies platform_admin INSERT on tenants)
    async with AsyncPlatformSessionLocal() as psession:
        async with psession.begin():
            await psession.execute(
                text(
                    "INSERT INTO tenants (id, name, status, is_platform, plan, rate_limit) VALUES (:id, :name, 'active', false, 'free', 60)"
                ),
                {"id": tenant_a, "name": f"SupaA-{tenant_a.hex[:8]}"},
            )
            await psession.execute(
                text(
                    "INSERT INTO tenants (id, name, status, is_platform, plan, rate_limit) VALUES (:id, :name, 'active', false, 'free', 60)"
                ),
                {"id": tenant_b, "name": f"SupaB-{tenant_b.hex[:8]}"},
            )

    try:
        # rag_app cannot insert into tenants
        with pytest.raises(Exception):
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await session.execute(
                        text(
                            "INSERT INTO tenants (id, name, status, is_platform, plan, rate_limit) VALUES (:id, 'Illegal', 'active', false, 'free', 60)"
                        ),
                        {"id": uuid.uuid4()},
                    )

        # Insert document & chunk under Tenant A (simulating ingestion under rag_app)
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_a)
                session.add(
                    Document(
                        id=doc_a,
                        tenant_id=tenant_a,
                        title="Supa Doc",
                        source_hash=f"hash-{doc_a.hex}",
                        status=DocumentStatus.indexed,
                        version=1,
                    )
                )
                await session.flush()
                session.add(
                    Chunk(
                        id=uuid.uuid4(),
                        tenant_id=tenant_a,
                        document_id=doc_a,
                        version=1,
                        chunk_index=0,
                        content="Supabase RLS test chunk",
                    )
                )

        # Tenant B cannot see Tenant A's document or chunk
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_b)
                doc_count_b = (
                    await session.execute(
                        text("SELECT count(*) FROM documents WHERE id = :id"),
                        {"id": doc_a},
                    )
                ).scalar_one()
                chunk_count_b = (
                    await session.execute(
                        text("SELECT count(*) FROM chunks WHERE document_id = :id"),
                        {"id": doc_a},
                    )
                ).scalar_one()
                assert doc_count_b == 0
                assert chunk_count_b == 0

        # Unscoped rag_app sees 0 documents
        async with AsyncSessionLocal() as session:
            async with session.begin():
                count_unscoped = (
                    await session.execute(
                        text("SELECT count(*) FROM documents WHERE id = :id"),
                        {"id": doc_a},
                    )
                ).scalar_one()
                assert count_unscoped == 0
    finally:
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_a)
                await session.execute(
                    text("DELETE FROM chunks WHERE document_id = :id"), {"id": doc_a}
                )
                await session.execute(
                    text("DELETE FROM documents WHERE id = :id"), {"id": doc_a}
                )
        admin_url, admin_args = _asyncpg_engine_config(get_settings().DATABASE_URL)
        admin_engine = create_async_engine(admin_url, connect_args=admin_args)
        try:
            async with admin_engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM tenants WHERE id IN (:a, :b)"),
                    {"a": tenant_a, "b": tenant_b},
                )
        finally:
            await admin_engine.dispose()


@pytest.mark.asyncio
async def test_platform_admin_cannot_access_tenant_documents():
    with pytest.raises(Exception):
        async with AsyncPlatformSessionLocal() as psession:
            async with psession.begin():
                await psession.execute(text("SELECT count(*) FROM documents"))
