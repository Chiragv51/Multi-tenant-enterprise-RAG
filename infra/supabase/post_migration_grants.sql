-- ============================================================================
-- Supabase Free Tier Post-Migration Grants (Run SECOND in Supabase SQL Editor)
-- Execute AFTER `alembic upgrade head` completes.
-- Idempotent: enforces exact enterprise least-privilege permissions from
-- infra/postgres/roles.sql across all migrated tables.
-- ============================================================================

-- 1. Re-assert NOSUPERUSER and NOBYPASSRLS on runtime roles
ALTER ROLE rag_app WITH NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE rag_platform_admin WITH NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;

GRANT USAGE ON SCHEMA public TO rag_app, rag_platform_admin;

-- 2. Runtime application role (rag_app): DML on tenant-scoped tables only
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
TO rag_app;

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO rag_app;

-- Restrict rag_app on tenants table to SELECT only (cannot INSERT/UPDATE/DELETE tenants)
GRANT SELECT ON TABLE public.tenants TO rag_app;
REVOKE INSERT, UPDATE, DELETE ON TABLE public.tenants FROM rag_app;

-- Ensure rag_app cannot tamper with Alembic migration metadata
REVOKE ALL ON TABLE public.alembic_version FROM rag_app;

-- 3. Platform admin role (rag_platform_admin): restricted strictly to tenants table
GRANT SELECT, INSERT, UPDATE ON TABLE public.tenants TO rag_platform_admin;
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
FROM rag_platform_admin;
