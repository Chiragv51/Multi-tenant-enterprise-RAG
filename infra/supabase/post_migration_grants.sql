-- ============================================================================
-- Supabase Free Tier Post-Migration Grants (Run SECOND in Supabase SQL Editor)
-- Execute AFTER `alembic upgrade head` completes.
-- Idempotent & compatible with Supabase non-superuser SQL Editor.
-- Enforces least-privilege permissions matching infra/postgres/roles.sql.
-- ============================================================================

-- 1. Verify runtime roles do not have SUPERUSER or BYPASSRLS
DO $$
DECLARE
    v_super boolean;
    v_bypass boolean;
BEGIN
    SELECT rolsuper, rolbypassrls INTO v_super, v_bypass
    FROM pg_catalog.pg_roles WHERE rolname = 'rag_demo_app';
    IF v_super IS NULL OR v_super OR v_bypass THEN
        RAISE EXCEPTION 'Security violation on rag_demo_app (missing or elevated privileges).';
    END IF;

    SELECT rolsuper, rolbypassrls INTO v_super, v_bypass
    FROM pg_catalog.pg_roles WHERE rolname = 'rag_demo_platform_admin';
    IF v_super IS NULL OR v_super OR v_bypass THEN
        RAISE EXCEPTION 'Security violation on rag_demo_platform_admin (missing or elevated privileges).';
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO rag_demo_app, rag_demo_platform_admin;

-- 2. Runtime application role (rag_demo_app): DML on tenant-scoped tables only
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.users,
    public.groups,
    public.user_groups,
    public.documents,
    public.document_acl,
    public.chunks,
    public.ingestion_jobs,
    public.usage_events,
    public.api_keys
TO rag_demo_app;

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO rag_demo_app;

-- Restrict rag_demo_app on tenants table to SELECT only (cannot INSERT/UPDATE/DELETE tenants)
GRANT SELECT ON TABLE public.tenants TO rag_demo_app;
REVOKE INSERT, UPDATE, DELETE ON TABLE public.tenants FROM rag_demo_app;

-- Ensure rag_demo_app cannot tamper with Alembic migration metadata
REVOKE ALL ON TABLE public.alembic_version FROM rag_demo_app;

-- 3. Platform admin role (rag_demo_platform_admin): restricted strictly to tenants table
GRANT SELECT, INSERT, UPDATE ON TABLE public.tenants TO rag_demo_platform_admin;
REVOKE ALL ON TABLE
    public.users,
    public.groups,
    public.user_groups,
    public.documents,
    public.document_acl,
    public.chunks,
    public.ingestion_jobs,
    public.usage_events,
    public.api_keys,
    public.alembic_version
FROM rag_demo_platform_admin;
