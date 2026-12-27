"""tests/security/test_t5_database_isolation.py — Consolidated Database-Level Isolation Tests (T5).

Covers:
1. Catalog verification:
   - All tenant-scoped tables have RLS enabled (relrowsecurity = true) and FORCE RLS (relforcerowsecurity = true).
   - Every tenant table possesses the expected `tenant_isolation` policy with both USING and WITH CHECK.
2. Runtime role verification:
   - `rag_app` is NOSUPERUSER, NOBYPASSRLS, does not own tables, and does not inherit `rag_user`.
3. No-tenant-context behavior:
   - Requests without tenant context return zero rows under `rag_app`.
4. Cross-tenant reads:
   - Two tenants with deliberately overlapping user emails and document titles remain strictly isolated.
5. Cross-tenant writes:
   - Cross-tenant INSERT is rejected by RLS WITH CHECK.
   - Cross-tenant UPDATE affects 0 rows.
   - Cross-tenant DELETE affects 0 rows.
6. Composite foreign key cross-tenant association guards:
   - Cross-tenant UserGroup and DocumentACL associations are rejected by composite foreign keys.
7. Connection pool isolation:
   - Transaction-local tenant context is cleared on commit and rollback.
   - Interleaved concurrent transactions using asyncio synchronization exhibit zero context leakage.
8. Tenants table permissions:
   - `rag_app` has read-only access to `tenants` (cannot INSERT, UPDATE, DELETE).
   - `rag_platform_admin` has intended access to `tenants`.
9. Platform-admin role restrictions:
   - `rag_platform_admin` cannot access customer-sensitive tables (documents, chunks, document_acl, etc.).
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.models import (
    APIKey,
    Chunk,
    Document,
    DocumentACL,
    DocumentStatus,
    Group,
    IngestionJob,
    PrincipalType,
    Tenant,
    TenantStatus,
    User,
    UserGroup,
)
from app.db.session import (
    AsyncPlatformSessionLocal,
    AsyncSessionLocal,
    set_tenant_context,
)

settings = get_settings()

TENANT_SCOPED_TABLES = [
    "api_keys",
    "chunks",
    "document_acl",
    "documents",
    "groups",
    "ingestion_jobs",
    "usage_events",
    "user_groups",
    "users",
]


# ==============================================================================
# 1. Catalog Verification Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_all_tenant_tables_have_rls_and_force_rls() -> None:
    """Verify in PostgreSQL catalog that every table with tenant_id has RLS and FORCE RLS enabled."""
    async with AsyncAdminSessionLocal() as session:
        stmt = text("""
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind = 'r'
              AND c.relname = ANY(:tables);
            """)
        result = await session.execute(stmt, {"tables": TENANT_SCOPED_TABLES})
        rows = {row[0]: (row[1], row[2]) for row in result.fetchall()}

        for table in TENANT_SCOPED_TABLES:
            assert table in rows, f"Table '{table}' was not found in public schema!"
            rls_enabled, force_rls = rows[table]
            assert (
                rls_enabled is True
            ), f"Security violation: Table '{table}' does NOT have Row-Level Security enabled!"
            assert force_rls is True, (
                f"Security violation: Table '{table}' does NOT have FORCE Row-Level Security enabled! "
                "Table owners or elevated roles could bypass RLS without FORCE ROW LEVEL SECURITY."
            )


@pytest.mark.asyncio
async def test_all_tenant_tables_have_tenant_isolation_policy() -> None:
    """Verify that every tenant table has a tenant_isolation policy with both USING and WITH CHECK."""
    async with AsyncAdminSessionLocal() as session:
        stmt = text("""
            SELECT tablename, policyname, cmd, qual, with_check
            FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = ANY(:tables);
            """)
        result = await session.execute(stmt, {"tables": TENANT_SCOPED_TABLES})
        policies = {row[0]: row for row in result.fetchall()}

        for table in TENANT_SCOPED_TABLES:
            assert (
                table in policies
            ), f"Security violation: Table '{table}' has no RLS policies defined!"
            _, policyname, cmd, qual, with_check = policies[table]
            assert (
                policyname == "tenant_isolation"
            ), f"Expected policy 'tenant_isolation' on table '{table}', got '{policyname}'"
            assert cmd == "ALL", f"Expected cmd 'ALL' on table '{table}', got '{cmd}'"
            assert (
                "current_setting('app.tenant_id'" in qual
            ), f"Policy qual on '{table}' does not check app.tenant_id: {qual}"
            assert (
                "current_setting('app.tenant_id'" in with_check
            ), f"Policy with_check on '{table}' does not check app.tenant_id: {with_check}"


# ==============================================================================
# 2. Runtime Role Verification Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_rag_app_role_attributes_and_privileges() -> None:
    """Verify that rag_app is NOSUPERUSER, NOBYPASSRLS, and does not own tables or inherit rag_user."""
    async with AsyncSessionLocal() as session:
        # 1. Verify current role and flags
        role_res = await session.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls, rolinherit "
                "FROM pg_roles WHERE rolname = current_user;"
            )
        )
        role_name, is_super, bypass_rls, _ = role_res.one()
        assert role_name == "rag_app"
        assert is_super is False, "Critical: rag_app must NOT be a superuser!"
        assert bypass_rls is False, "Critical: rag_app must NOT have BYPASSRLS!"

        # 2. Verify rag_app does not inherit or belong to rag_user
        member_res = await session.execute(
            text("SELECT pg_has_role('rag_app', 'rag_user', 'member');")
        )
        assert (
            member_res.scalar_one() is False
        ), "Critical: rag_app must not inherit or belong to rag_user!"

        # 3. Verify rag_app does not own any tenant tables
        owner_res = await session.execute(
            text(
                "SELECT tablename, tableowner FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename = ANY(:tables);",
            ),
            {"tables": TENANT_SCOPED_TABLES},
        )
        for t_name, owner in owner_res.fetchall():
            assert (
                owner != "rag_app"
            ), f"Security violation: Table '{t_name}' is owned by rag_app!"
            assert (
                owner == "rag_user"
            ), f"Expected table '{t_name}' to be owned by 'rag_user', got '{owner}'"


# ==============================================================================
# 3. No-Tenant-Context Behavior
# ==============================================================================


@pytest.mark.asyncio
async def test_no_tenant_context_returns_zero_rows_under_rls() -> None:
    """When rag_app queries tenant tables without setting app.tenant_id, 0 rows are returned."""
    async with AsyncSessionLocal() as session:
        # Ensure setting is empty
        res = await session.execute(
            text("SELECT current_setting('app.tenant_id', true);")
        )
        val = res.scalar_one()
        assert val == "" or val is None

        # Queries across tenant models must all return empty results
        assert len((await session.scalars(select(User))).all()) == 0
        assert len((await session.scalars(select(Document))).all()) == 0
        assert len((await session.scalars(select(Group))).all()) == 0
        assert len((await session.scalars(select(APIKey))).all()) == 0
        assert len((await session.scalars(select(DocumentACL))).all()) == 0
        assert len((await session.scalars(select(Chunk))).all()) == 0


# ==============================================================================
# 4. Cross-Tenant Read & Write Isolation with Overlapping Data
# ==============================================================================


@pytest.mark.asyncio
async def test_cross_tenant_read_and_write_isolation() -> None:
    """Test two tenants with identical emails/titles; verify complete read/write isolation."""
    unique_suffix = uuid.uuid4().hex[:8]
    overlap_email = f"shared.employee.{unique_suffix}@enterprise.test"
    overlap_title = f"Confidential Roadmap {unique_suffix}"

    # Setup: Seed two tenants using elevated admin connection
    async with AsyncAdminSessionLocal() as admin_sess:
        async with admin_sess.begin():
            t_alpha = Tenant(
                name=f"TenantAlpha_{unique_suffix}",
                status=TenantStatus.active,
            )
            t_beta = Tenant(
                name=f"TenantBeta_{unique_suffix}",
                status=TenantStatus.active,
            )
            admin_sess.add_all([t_alpha, t_beta])
            await admin_sess.flush()
            alpha_id = t_alpha.id
            beta_id = t_beta.id

            await set_tenant_context(admin_sess, alpha_id)
            user_alpha = User(
                tenant_id=alpha_id,
                email=overlap_email,
                role="employee",
            )
            doc_alpha = Document(
                tenant_id=alpha_id,
                title=overlap_title,
                source_hash=f"hash_alpha_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            admin_sess.add_all([user_alpha, doc_alpha])
            await admin_sess.flush()
            alpha_user_id = user_alpha.id
            alpha_doc_id = doc_alpha.id

            await set_tenant_context(admin_sess, beta_id)
            user_beta = User(
                tenant_id=beta_id,
                email=overlap_email,
                role="employee",
            )
            doc_beta = Document(
                tenant_id=beta_id,
                title=overlap_title,
                source_hash=f"hash_beta_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            admin_sess.add_all([user_beta, doc_beta])
            await admin_sess.flush()
            beta_user_id = user_beta.id
            beta_doc_id = doc_beta.id

    try:
        # 1. READ Isolation under Tenant Alpha
        async with AsyncSessionLocal() as app_sess:
            async with app_sess.begin():
                await set_tenant_context(app_sess, alpha_id)

                # User query returns only Alpha user
                users = (
                    await app_sess.scalars(
                        select(User).where(User.email == overlap_email)
                    )
                ).all()
                assert len(users) == 1
                assert users[0].id == alpha_user_id
                assert users[0].tenant_id == alpha_id

                # Document query returns only Alpha document
                docs = (
                    await app_sess.scalars(
                        select(Document).where(Document.title == overlap_title)
                    )
                ).all()
                assert len(docs) == 1
                assert docs[0].id == alpha_doc_id
                assert docs[0].tenant_id == alpha_id

                # Direct lookup for Beta records returns None under RLS
                assert await app_sess.get(User, beta_user_id) is None
                assert await app_sess.get(Document, beta_doc_id) is None

        # 2. READ Isolation under Tenant Beta
        async with AsyncSessionLocal() as app_sess:
            async with app_sess.begin():
                await set_tenant_context(app_sess, beta_id)

                users = (
                    await app_sess.scalars(
                        select(User).where(User.email == overlap_email)
                    )
                ).all()
                assert len(users) == 1
                assert users[0].id == beta_user_id
                assert users[0].tenant_id == beta_id

                assert await app_sess.get(User, alpha_user_id) is None
                assert await app_sess.get(Document, alpha_doc_id) is None

        # 3. WRITE Isolation: Cross-tenant INSERT rejected by RLS WITH CHECK
        async with AsyncSessionLocal() as app_sess:
            async with app_sess.begin():
                await set_tenant_context(app_sess, alpha_id)

                # Attempting to insert a user for Beta while in Alpha context
                bad_user = User(
                    tenant_id=beta_id,
                    email=f"rogue.{unique_suffix}@enterprise.test",
                    role="employee",
                )
                app_sess.add(bad_user)
                with pytest.raises(DBAPIError) as exc_info:
                    await app_sess.flush()
                assert (
                    "violates row-level security policy" in str(exc_info.value).lower()
                )

        # 4. WRITE Isolation: Cross-tenant UPDATE affects 0 rows
        async with AsyncSessionLocal() as app_sess:
            async with app_sess.begin():
                await set_tenant_context(app_sess, alpha_id)

                # Attempt to update Beta user's role while scoped to Alpha
                res = await app_sess.execute(
                    update(User)
                    .where(User.id == beta_user_id)
                    .values(role="tenant_admin")
                )
                assert res.rowcount == 0

        # Verify Beta user's role was unaffected
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                await set_tenant_context(admin_sess, beta_id)
                u_check = await admin_sess.get(User, beta_user_id)
                assert u_check is not None
                assert u_check.role == "employee"

        # 5. WRITE Isolation: Cross-tenant DELETE affects 0 rows
        async with AsyncSessionLocal() as app_sess:
            async with app_sess.begin():
                await set_tenant_context(app_sess, alpha_id)

                res = await app_sess.execute(
                    delete(User).where(User.id == beta_user_id)
                )
                assert res.rowcount == 0

        # Verify Beta user still exists
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                await set_tenant_context(admin_sess, beta_id)
                u_check = await admin_sess.get(User, beta_user_id)
                assert u_check is not None

    finally:
        # Cleanup
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                await admin_sess.execute(
                    delete(Document).where(Document.tenant_id.in_([alpha_id, beta_id]))
                )
                await admin_sess.execute(
                    delete(User).where(User.tenant_id.in_([alpha_id, beta_id]))
                )
                await admin_sess.execute(
                    delete(Tenant).where(Tenant.id.in_([alpha_id, beta_id]))
                )


# ==============================================================================
# 5. Composite Foreign Key Isolation Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_composite_foreign_key_cross_tenant_association_rejected() -> None:
    """Composite FKs (tenant_id + foreign_id) must reject cross-tenant relationships."""
    unique_suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as admin_sess:
        async with admin_sess.begin():
            t1 = Tenant(name=f"CompFK_T1_{unique_suffix}", status=TenantStatus.active)
            t2 = Tenant(name=f"CompFK_T2_{unique_suffix}", status=TenantStatus.active)
            admin_sess.add_all([t1, t2])
            await admin_sess.flush()
            t1_id, t2_id = t1.id, t2.id

            await set_tenant_context(admin_sess, t1_id)
            user_t1 = User(
                tenant_id=t1_id, email=f"u1.{unique_suffix}@t1.org", role="employee"
            )
            doc_t1 = Document(
                tenant_id=t1_id,
                title=f"Doc T1 {unique_suffix}",
                source_hash=f"h1_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            admin_sess.add_all([user_t1, doc_t1])

            await set_tenant_context(admin_sess, t2_id)
            group_t2 = Group(tenant_id=t2_id, name=f"Group T2 {unique_suffix}")
            admin_sess.add(group_t2)
            await admin_sess.flush()

            u1_id = user_t1.id
            d1_id = doc_t1.id
            g2_id = group_t2.id

    try:
        # 1. UserGroup cross-tenant association (User from T1 placed into Group from T2)
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                bad_ug = UserGroup(tenant_id=t1_id, user_id=u1_id, group_id=g2_id)
                admin_sess.add(bad_ug)
                with pytest.raises(DBAPIError) as exc_info:
                    await admin_sess.flush()
                err_str = str(exc_info.value).lower()
                assert (
                    "fk_user_groups_group" in err_str
                    or "foreign key constraint" in err_str
                )

        # 2. DocumentACL cross-tenant group association (Doc from T1 granting to Group from T2)
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                bad_acl = DocumentACL(
                    tenant_id=t1_id,
                    document_id=d1_id,
                    principal_type=PrincipalType.group,
                    group_id=g2_id,
                )
                admin_sess.add(bad_acl)
                with pytest.raises(DBAPIError) as exc_info:
                    await admin_sess.flush()
                err_str = str(exc_info.value).lower()
                assert (
                    "fk_document_acl_group" in err_str
                    or "foreign key constraint" in err_str
                )
    finally:
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                await admin_sess.execute(
                    delete(Document).where(Document.tenant_id.in_([t1_id, t2_id]))
                )
                await admin_sess.execute(
                    delete(Group).where(Group.tenant_id.in_([t1_id, t2_id]))
                )
                await admin_sess.execute(
                    delete(User).where(User.tenant_id.in_([t1_id, t2_id]))
                )
                await admin_sess.execute(
                    delete(Tenant).where(Tenant.id.in_([t1_id, t2_id]))
                )


# ==============================================================================
# 6. Connection Pool Isolation & Interleaved Synchronization
# ==============================================================================


@pytest.mark.asyncio
async def test_connection_pool_isolation_on_commit_and_rollback() -> None:
    """Verify transaction-local tenant context is immediately wiped on commit and on rollback."""
    test_tenant = uuid.uuid4()

    # Commit cleans up context
    async with AsyncSessionLocal() as sess:
        async with sess.begin():
            await set_tenant_context(sess, test_tenant)
            res = await sess.execute(
                text("SELECT current_setting('app.tenant_id', true);")
            )
            assert res.scalar_one() == str(test_tenant)

    async with AsyncSessionLocal() as sess:
        res = await sess.execute(text("SELECT current_setting('app.tenant_id', true);"))
        val = res.scalar_one()
        assert val == "" or val is None

    # Rollback cleans up context
    async with AsyncSessionLocal() as sess:
        try:
            async with sess.begin():
                await set_tenant_context(sess, test_tenant)
                raise RuntimeError("Forced rollback")
        except RuntimeError:
            pass

    async with AsyncSessionLocal() as sess:
        res = await sess.execute(text("SELECT current_setting('app.tenant_id', true);"))
        val = res.scalar_one()
        assert val == "" or val is None


@pytest.mark.asyncio
async def test_concurrent_interleaved_transactions_using_asyncio_sync() -> None:
    """Verify concurrent interleaved transactions on shared pool using asyncio synchronization."""
    unique_suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as admin_sess:
        async with admin_sess.begin():
            t1 = Tenant(
                name=f"Interleaved_T1_{unique_suffix}", status=TenantStatus.active
            )
            t2 = Tenant(
                name=f"Interleaved_T2_{unique_suffix}", status=TenantStatus.active
            )
            admin_sess.add_all([t1, t2])
            await admin_sess.flush()
            t1_id, t2_id = t1.id, t2.id

            await set_tenant_context(admin_sess, t1_id)
            u1 = User(
                tenant_id=t1_id, email=f"sync1.{unique_suffix}@t1.org", role="employee"
            )
            admin_sess.add(u1)

            await set_tenant_context(admin_sess, t2_id)
            u2 = User(
                tenant_id=t2_id, email=f"sync2.{unique_suffix}@t2.org", role="employee"
            )
            admin_sess.add(u2)
            await admin_sess.flush()

    # Event synchronization to guarantee interleaved execution steps
    step1_t1_context_set = asyncio.Event()
    step2_t2_context_set = asyncio.Event()

    async def worker_t1() -> None:
        async with AsyncSessionLocal() as sess:
            async with sess.begin():
                await set_tenant_context(sess, t1_id)
                step1_t1_context_set.set()
                # Wait until worker T2 sets its context
                await step2_t2_context_set.wait()

                # Verify T1 context is unaffected by T2
                users = (await sess.scalars(select(User))).all()
                assert len(users) == 1
                assert users[0].tenant_id == t1_id

    async def worker_t2() -> None:
        # Wait until worker T1 has set context
        await step1_t1_context_set.wait()
        async with AsyncSessionLocal() as sess:
            async with sess.begin():
                await set_tenant_context(sess, t2_id)
                step2_t2_context_set.set()

                # Verify T2 context sees only T2
                users = (await sess.scalars(select(User))).all()
                assert len(users) == 1
                assert users[0].tenant_id == t2_id

    try:
        await asyncio.gather(worker_t1(), worker_t2())
    finally:
        async with AsyncAdminSessionLocal() as admin_sess:
            async with admin_sess.begin():
                await admin_sess.execute(
                    delete(User).where(User.tenant_id.in_([t1_id, t2_id]))
                )
                await admin_sess.execute(
                    delete(Tenant).where(Tenant.id.in_([t1_id, t2_id]))
                )


# ==============================================================================
# 7. Tenants Table Permissions & Role Boundary Verification
# ==============================================================================


@pytest.mark.asyncio
async def test_tenants_table_permissions_for_app_and_platform_admin() -> None:
    """Verify grant-based permissions on tenants table for rag_app vs rag_platform_admin."""
    unique_suffix = uuid.uuid4().hex[:8]

    # 1. Unscoped rag_app sees 0 tenants; pre-auth lookup returns only the hinted tenant
    async with AsyncSessionLocal() as app_sess:
        async with app_sess.begin():
            unscoped = await app_sess.execute(select(Tenant.id).limit(1))
            assert unscoped.scalar_one_or_none() is None
            await app_sess.execute(
                text("SELECT set_config('app.tenant_lookup_hint', 'citycare', true)")
            )
            res = await app_sess.execute(select(Tenant.id).limit(1))
            assert res.scalar_one_or_none() is not None

    # 2. rag_app cannot INSERT into tenants
    async with AsyncSessionLocal() as app_sess:
        async with app_sess.begin():
            rogue_tenant = Tenant(
                name=f"RogueTenant_{unique_suffix}",
                status=TenantStatus.active,
            )
            app_sess.add(rogue_tenant)
            with pytest.raises(DBAPIError) as exc_info:
                await app_sess.flush()
            assert "permission denied for table tenants" in str(exc_info.value).lower()

    # 3. rag_platform_admin CAN insert and update tenants
    async with AsyncPlatformSessionLocal() as plat_sess:
        async with plat_sess.begin():
            plat_tenant = Tenant(
                name=f"PlatManaged_{unique_suffix}",
                status=TenantStatus.active,
            )
            plat_sess.add(plat_tenant)
            await plat_sess.flush()
            plat_t_id = plat_tenant.id

            plat_tenant.status = TenantStatus.suspended
            await plat_sess.flush()

    # Cleanup
    async with AsyncAdminSessionLocal() as admin_sess:
        async with admin_sess.begin():
            await admin_sess.execute(delete(Tenant).where(Tenant.id == plat_t_id))


@pytest.mark.asyncio
async def test_rag_platform_admin_cannot_access_customer_data() -> None:
    """Verify that rag_platform_admin has zero access to customer data tables."""
    for model in (Document, Chunk, DocumentACL, IngestionJob):
        async with AsyncPlatformSessionLocal() as plat_sess:
            with pytest.raises(DBAPIError) as exc_info:
                await plat_sess.execute(select(model).limit(1))
            assert "permission denied for table" in str(exc_info.value).lower()
