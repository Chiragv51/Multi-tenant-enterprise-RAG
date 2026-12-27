-- ============================================================================
-- Supabase Free Tier Pre-Migration Setup (Run FIRST in Supabase SQL Editor)
-- Execute BEFORE running `alembic upgrade head`.
-- Preserves PostgreSQL RLS + FORCE RLS with least-privilege runtime roles.
-- ============================================================================

-- 1. Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- 2. Create or harden least-privilege roles (LOGIN, NOSUPERUSER, NOBYPASSRLS)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'rag_app') THEN
        CREATE ROLE rag_app WITH
            LOGIN
            PASSWORD 'CHANGE_ME_RAG_APP_PASSWORD'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION
            NOBYPASSRLS;
    ELSE
        ALTER ROLE rag_app WITH
            LOGIN
            PASSWORD 'CHANGE_ME_RAG_APP_PASSWORD'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION
            NOBYPASSRLS;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'rag_platform_admin') THEN
        CREATE ROLE rag_platform_admin WITH
            LOGIN
            PASSWORD 'CHANGE_ME_RAG_PLATFORM_PASSWORD'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION
            NOBYPASSRLS;
    ELSE
        ALTER ROLE rag_platform_admin WITH
            LOGIN
            PASSWORD 'CHANGE_ME_RAG_PLATFORM_PASSWORD'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION
            NOBYPASSRLS;
    END IF;
END
$$;

-- 3. Schema usage (no DDL privileges granted to runtime roles)
GRANT USAGE ON SCHEMA public TO rag_app, rag_platform_admin;

-- 4. Default privileges for tables/sequences created by migration owner (postgres)
-- Only rag_app receives default DML; tenants & platform_admin restrictions are
-- enforced explicitly in infra/supabase/post_migration_grants.sql after Alembic runs.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO rag_app;
