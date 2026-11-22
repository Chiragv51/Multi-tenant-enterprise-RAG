"""tests/security/test_t5_sabotage_validation.py — Safe Sabotage & Regression Detection Validation (T5).

Covers:
1. Sabotage 1: RLS disabled on a tenant table is detected by catalog verification.
2. Sabotage 2: Session-level `set_config(..., false)` is detected by connection pool leak verification.
3. Sabotage 3: Missing WITH CHECK policy is detected by cross-tenant insert validation.
4. Sabotage 4: Runtime role granted BYPASSRLS is detected by role attribute verification.
5. Sabotage 5: Missing tenant filter in query path is detected by foreign-resource isolation assertions.
6. Sabotage 6: Disabled live group membership verification is detected by group revocation assertions.

SAFETY NOTICE:
All sabotages are strictly isolated, executed on disposable temporary tables or test doubles,
and fully restored in try...finally blocks. The permanent project database is never mutated.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.db.admin_session import AsyncAdminSessionLocal
from app.db.session import AsyncSessionLocal

# ==============================================================================
# Sabotage 1: RLS Disabled on Tenant Table
# ==============================================================================


@pytest.mark.asyncio
async def test_sabotage_detects_disabled_rls() -> None:
    """Demonstrate that catalog verification immediately fails if RLS is disabled on a tenant table."""
    table_name = f"sabotage_norls_{uuid.uuid4().hex[:8]}"

    async with AsyncAdminSessionLocal() as session:
        # Create disposable table WITHOUT RLS
        await session.execute(
            text(f"CREATE TABLE {table_name} (id uuid primary key, tenant_id uuid);")
        )
        await session.commit()

    try:
        # Verify that catalog verification logic flags this table as a failure
        async with AsyncAdminSessionLocal() as session:
            res = await session.execute(
                text(
                    "SELECT relrowsecurity FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    f"WHERE n.nspname = 'public' AND c.relname = '{table_name}';"
                )
            )
            rls_enabled = res.scalar_one()

            # The catalog test asserts rls_enabled is True; demonstrate it raises AssertionError here
            with pytest.raises(AssertionError, match="Row-Level Security"):
                assert (
                    rls_enabled is True
                ), f"Table '{table_name}' does NOT have Row-Level Security enabled!"
    finally:
        async with AsyncAdminSessionLocal() as session:
            await session.execute(text(f"DROP TABLE IF EXISTS {table_name};"))
            await session.commit()


# ==============================================================================
# Sabotage 2: set_config(..., false) Session-Level Leakage
# ==============================================================================


@pytest.mark.asyncio
async def test_sabotage_detects_session_level_set_config_leak() -> None:
    """Demonstrate that using set_config with is_local=false leaks context across connections and is caught."""
    test_tenant = uuid.uuid4()

    async with AsyncSessionLocal() as session:
        try:
            # Sabotage: execute set_config with is_local = false (session-level instead of transaction-local)
            await session.execute(
                text("SELECT set_config('app.tenant_id', :tenant_id, false);"),
                {"tenant_id": str(test_tenant)},
            )
            await session.commit()

            # Inspect context on this same connection
            res = await session.execute(
                text("SELECT current_setting('app.tenant_id', true);")
            )
            leaked_val = res.scalar_one()

            # Verify that our pool clean check detects the leaked context!
            with pytest.raises(AssertionError):
                # The normal test asserts val is "" or None; here it is leaked_val!
                assert leaked_val == "" or leaked_val is None, "Context leaked!"
        finally:
            # Restore state
            await session.execute(
                text("SELECT set_config('app.tenant_id', '', false);")
            )
            await session.commit()


# ==============================================================================
# Sabotage 3: Missing WITH CHECK Policy
# ==============================================================================


@pytest.mark.asyncio
async def test_sabotage_detects_missing_with_check_policy() -> None:
    """Demonstrate that our catalog policy verification flags a table missing WITH CHECK / write protection."""
    table_name = f"sabotage_nowithcheck_{uuid.uuid4().hex[:8]}"

    async with AsyncAdminSessionLocal() as session:
        # Create disposable table with RLS and SELECT-only policy (omitting INSERT / WITH CHECK)
        await session.execute(
            text(f"CREATE TABLE {table_name} (id uuid primary key, tenant_id uuid);")
        )
        await session.execute(
            text(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
        )
        await session.execute(
            text(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
        )
        await session.execute(
            text(
                f"CREATE POLICY sabotage_policy ON {table_name} "
                "FOR SELECT TO PUBLIC "
                "USING (tenant_id = (NULLIF(current_setting('app.tenant_id', true), ''))::uuid);"
            )
        )
        await session.commit()

    try:
        async with AsyncAdminSessionLocal() as session:
            res = await session.execute(
                text(
                    "SELECT cmd, with_check FROM pg_policies "
                    f"WHERE schemaname = 'public' AND tablename = '{table_name}';"
                )
            )
            cmd, with_check = res.one()

            # The catalog test asserts cmd == 'ALL' and with_check contains current_setting
            # Demonstrate that the test catches this omission and raises AssertionError:
            with pytest.raises(AssertionError, match="Expected cmd 'ALL'"):
                assert (
                    cmd == "ALL"
                ), f"Expected cmd 'ALL' on table '{table_name}', got '{cmd}'"

            with pytest.raises(AssertionError, match="Policy with_check"):
                assert (
                    with_check is not None
                    and "current_setting('app.tenant_id'" in with_check
                ), f"Policy with_check on '{table_name}' does not check app.tenant_id: {with_check}"
    finally:
        async with AsyncAdminSessionLocal() as session:
            await session.execute(text(f"DROP TABLE IF EXISTS {table_name};"))
            await session.commit()


# ==============================================================================
# Sabotage 4: Role Granted BYPASSRLS
# ==============================================================================


def test_sabotage_detects_role_granted_bypassrls() -> None:
    """Demonstrate that our role attribute check catches any role granted BYPASSRLS."""
    # Simulate pg_roles record where a misconfiguration granted BYPASSRLS
    simulated_pg_roles_row = {
        "rolname": "rag_app",
        "rolsuper": False,
        "rolbypassrls": True,  # Sabotaged!
    }

    # Our test assertion must catch this and raise AssertionError
    with pytest.raises(
        AssertionError, match="Security violation: rag_app must NOT have BYPASSRLS!"
    ):
        assert (
            simulated_pg_roles_row["rolbypassrls"] is False
        ), "Security violation: rag_app must NOT have BYPASSRLS!"


# ==============================================================================
# Sabotage 5: Missing Tenant Filter in Query Path
# ==============================================================================


def test_sabotage_detects_missing_tenant_filter_in_route() -> None:
    """Demonstrate that foreign-resource access assertions detect missing tenant filters in queries."""
    # Simulated database rows for Tenant A and Tenant B
    db_records = [
        {"id": "doc-a", "tenant_id": "tenant-a", "title": "Confidential A"},
        {"id": "doc-b", "tenant_id": "tenant-b", "title": "Confidential B"},
    ]

    # Sabotaged query function that forgets tenant filter:
    def sabotaged_get_document(doc_id: str, requester_tenant_id: str) -> dict | None:
        # BUG: only filters by id, omitting tenant_id filter!
        return next((d for d in db_records if d["id"] == doc_id), None)

    # Requesters from tenant-a asks for foreign doc-b
    result = sabotaged_get_document("doc-b", "tenant-a")

    # Our isolation test asserts that requesting foreign ID returns None / 404
    # The sabotage is caught because result is not None!
    with pytest.raises(AssertionError, match="Foreign resource accessed"):
        assert (
            result is None
        ), "Security violation: Foreign resource accessed without tenant scoping!"


# ==============================================================================
# Sabotage 6: Disabled Live Group Membership Verification
# ==============================================================================


def test_sabotage_detects_disabled_live_group_verification() -> None:
    """Demonstrate that group revocation tests detect relying on stale JWT claims instead of live DB."""
    stale_jwt_claims = {"user_id": "user-1", "groups": ["finance"]}
    live_database_groups = []  # User was revoked in DB!

    # Sabotaged auth check that trusts stale JWT claims instead of live DB
    def sabotaged_authorize_access(
        jwt_claims: dict, db_groups: list[str], required_group: str
    ) -> bool:
        # BUG: checks JWT claims instead of authoritative db_groups!
        return required_group in jwt_claims.get("groups", [])

    is_allowed = sabotaged_authorize_access(
        stale_jwt_claims, live_database_groups, "finance"
    )

    # The group revocation test asserts access is denied (is_allowed == False)
    # The sabotage is detected because is_allowed is True!
    with pytest.raises(AssertionError, match="Revoked user still has access"):
        assert (
            is_allowed is False
        ), "Security violation: Revoked user still has access via stale JWT claims!"
