"""0008_tenants_rls

Enable and FORCE Row-Level Security on public.tenants with least-privilege
policies compatible with pre-auth tenant lookup, scoped runtime sessions,
and platform-admin tenant provisioning.
"""

from __future__ import annotations

from alembic import op

revision: str = "0008"
down_revision: str = "0007"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    op.execute('ALTER TABLE "tenants" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "tenants" FORCE ROW LEVEL SECURITY')

    op.execute("""
        CREATE POLICY tenants_select_policy ON "tenants"
        FOR SELECT
        USING (
            current_user IN (
                'rag_platform_admin',
                'rag_demo_platform_admin',
                'rag_user',
                'postgres'
            )
            OR id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            OR (
                NULLIF(current_setting('app.tenant_lookup_hint', true), '') IS NOT NULL
                AND (
                    lower(btrim(name)) = NULLIF(current_setting('app.tenant_lookup_hint', true), '')
                    OR id::text = NULLIF(current_setting('app.tenant_lookup_hint', true), '')
                )
            )
        )
        """)

    op.execute("""
        CREATE POLICY tenants_insert_policy ON "tenants"
        FOR INSERT
        WITH CHECK (
            current_user IN (
                'rag_platform_admin',
                'rag_demo_platform_admin',
                'rag_user',
                'postgres'
            )
        )
        """)

    op.execute("""
        CREATE POLICY tenants_update_policy ON "tenants"
        FOR UPDATE
        USING (
            current_user IN (
                'rag_platform_admin',
                'rag_demo_platform_admin',
                'rag_user',
                'postgres'
            )
        )
        WITH CHECK (
            current_user IN (
                'rag_platform_admin',
                'rag_demo_platform_admin',
                'rag_user',
                'postgres'
            )
        )
        """)

    op.execute("""
        CREATE POLICY tenants_delete_policy ON "tenants"
        FOR DELETE
        USING (
            current_user IN ('rag_user', 'postgres')
        )
        """)


def downgrade() -> None:
    op.execute('DROP POLICY IF EXISTS tenants_delete_policy ON "tenants"')
    op.execute('DROP POLICY IF EXISTS tenants_update_policy ON "tenants"')
    op.execute('DROP POLICY IF EXISTS tenants_insert_policy ON "tenants"')
    op.execute('DROP POLICY IF EXISTS tenants_select_policy ON "tenants"')
    op.execute('ALTER TABLE "tenants" NO FORCE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "tenants" DISABLE ROW LEVEL SECURITY')
