-- ============================================================================
-- Supabase Free Tier Pre-Migration Setup (Run FIRST in Supabase SQL Editor)
-- Execute BEFORE running `alembic upgrade head`.
-- Compatible with Supabase SQL Editor (non-superuser `postgres` role).
-- Preserves PostgreSQL RLS + FORCE RLS with least-privilege runtime roles.
-- ============================================================================

-- 1. Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- 2. Create least-privilege demo roles (PostgreSQL defaults new roles to
--    NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOREPLICATION, NOBYPASSRLS).
--    Note: Avoids ALTER ROLE ... NOSUPERUSER/NOREPLICATION which fails with
--    SQLSTATE 42501 in Supabase SQL Editor when a role already exists with
--    elevated attributes or non-superuser caller restrictions.
DO $$
DECLARE
    v_app_super boolean;
    v_app_bypass boolean;
    v_plat_super boolean;
    v_plat_bypass boolean;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'rag_demo_app') THEN
        CREATE ROLE rag_demo_app WITH LOGIN PASSWORD 'CHANGE_ME_RAG_APP_PASSWORD';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'rag_demo_platform_admin') THEN
        CREATE ROLE rag_demo_platform_admin WITH LOGIN PASSWORD 'CHANGE_ME_RAG_PLATFORM_PASSWORD';
    END IF;

    -- Fail closed if either role has SUPERUSER or BYPASSRLS
    SELECT rolsuper, rolbypassrls INTO v_app_super, v_app_bypass
    FROM pg_catalog.pg_roles WHERE rolname = 'rag_demo_app';
    IF v_app_super OR v_app_bypass THEN
        RAISE EXCEPTION 'Security violation: rag_demo_app must not have SUPERUSER or BYPASSRLS (rolsuper=%, rolbypassrls=%).', v_app_super, v_app_bypass;
    END IF;

    SELECT rolsuper, rolbypassrls INTO v_plat_super, v_plat_bypass
    FROM pg_catalog.pg_roles WHERE rolname = 'rag_demo_platform_admin';
    IF v_plat_super OR v_plat_bypass THEN
        RAISE EXCEPTION 'Security violation: rag_demo_platform_admin must not have SUPERUSER or BYPASSRLS (rolsuper=%, rolbypassrls=%).', v_plat_super, v_plat_bypass;
    END IF;
END
$$;

-- 3. Schema usage (no DDL privileges granted to runtime roles)
GRANT USAGE ON SCHEMA public TO rag_demo_app, rag_demo_platform_admin;

-- 4. Default privileges for tables/sequences created by migration owner (postgres)
-- Only rag_demo_app receives default DML; tenants & platform_admin restrictions
-- are enforced explicitly in infra/supabase/post_migration_grants.sql after Alembic runs.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_demo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO rag_demo_app;
