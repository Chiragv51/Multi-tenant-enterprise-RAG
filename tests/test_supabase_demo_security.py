import uuid
from pathlib import Path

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
        APP_DATABASE_URL="postgresql+asyncpg://rag_demo_app.projref:secret@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=require",
    )
    assert cfg.APP_ENV == "demo"


def test_supabase_sql_scripts_avoid_42501_alter_role_and_assert_no_superuser():
    repo_root = Path(__file__).resolve().parent.parent
    pre_sql = (repo_root / "infra" / "supabase" / "setup_demo_roles.sql").read_text(
        encoding="utf-8"
    )
    post_sql = (
        repo_root / "infra" / "supabase" / "post_migration_grants.sql"
    ).read_text(encoding="utf-8")
    for sql in (pre_sql, post_sql):
        code_lines = [
            ln.strip().upper()
            for ln in sql.splitlines()
            if ln.strip() and not ln.strip().startswith("--")
        ]
        assert not any(ln.startswith("ALTER ROLE") for ln in code_lines)
        assert "rolsuper" in sql
        assert "rolbypassrls" in sql
        assert "RAISE EXCEPTION" in sql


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


@pytest.mark.asyncio
async def test_tenants_table_has_enable_and_force_rls():
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE relname = 'tenants' AND relnamespace = 'public'::regnamespace"
                )
            )
        ).one()
        assert row == (True, True)


@pytest.mark.asyncio
async def test_tenants_rls_isolates_scoped_select_and_blocks_runtime_writes():
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()

    async with AsyncPlatformSessionLocal() as psession:
        async with psession.begin():
            await psession.execute(
                text(
                    "INSERT INTO tenants (id, name, status, is_platform, plan, rate_limit) "
                    "VALUES (:id, :name, 'active', false, 'free', 60)"
                ),
                {"id": tenant_a, "name": f"RlsA-{tenant_a.hex[:8]}"},
            )
            await psession.execute(
                text(
                    "INSERT INTO tenants (id, name, status, is_platform, plan, rate_limit) "
                    "VALUES (:id, :name, 'active', false, 'free', 60)"
                ),
                {"id": tenant_b, "name": f"RlsB-{tenant_b.hex[:8]}"},
            )
            # Platform admin can UPDATE tenant status
            await psession.execute(
                text("UPDATE tenants SET plan = 'pro' WHERE id = :id"),
                {"id": tenant_a},
            )

    try:
        # Unset tenant context cannot enumerate tenants (fail-closed: 0 rows)
        async with AsyncSessionLocal() as session:
            async with session.begin():
                unscoped_count = (
                    await session.execute(
                        text("SELECT count(*) FROM tenants WHERE id IN (:a, :b)"),
                        {"a": tenant_a, "b": tenant_b},
                    )
                ).scalar_one()
                assert unscoped_count == 0

        # Narrow pre-auth lookup returns ONLY the intended tenant
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await session.execute(
                    text("SELECT set_config('app.tenant_lookup_hint', :h, true)"),
                    {"h": f"rlsa-{tenant_a.hex[:8]}"},
                )
                rows = (
                    (await session.execute(text("SELECT id FROM tenants")))
                    .scalars()
                    .all()
                )
                assert rows == [tenant_a]

        # Scoped to Tenant A: can see Tenant A, cannot see Tenant B
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_a)
                own_count = (
                    await session.execute(
                        text("SELECT count(*) FROM tenants WHERE id = :id"),
                        {"id": tenant_a},
                    )
                ).scalar_one()
                other_count = (
                    await session.execute(
                        text("SELECT count(*) FROM tenants WHERE id = :id"),
                        {"id": tenant_b},
                    )
                ).scalar_one()
                assert own_count == 1
                assert other_count == 0

        # rag_app cannot UPDATE or DELETE tenants
        with pytest.raises(Exception):
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await set_tenant_context(session, tenant_a)
                    await session.execute(
                        text("UPDATE tenants SET plan = 'enterprise' WHERE id = :id"),
                        {"id": tenant_a},
                    )

        with pytest.raises(Exception):
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await set_tenant_context(session, tenant_a)
                    await session.execute(
                        text("DELETE FROM tenants WHERE id = :id"),
                        {"id": tenant_a},
                    )
    finally:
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
