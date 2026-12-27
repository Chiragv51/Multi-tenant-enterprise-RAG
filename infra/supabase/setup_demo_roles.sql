-- ============================================================================
-- Supabase Free Tier Setup for Multi-Tenant Enterprise RAG Demo
-- Run this once in the Supabase SQL Editor before running Alembic migrations.
-- Preserves PostgreSQL RLS + FORCE RLS with non-superuser runtime roles.
-- ============================================================================

-- 1. Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- 2. Create non-superuser, non-bypassrls runtime roles
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'rag_app') THEN
        CREATE ROLE rag_app WITH LOGIN PASSWORD 'CHANGE_ME_RAG_APP_PASSWORD' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'rag_platform_admin') THEN
        CREATE ROLE rag_platform_admin WITH LOGIN PASSWORD 'CHANGE_ME_RAG_PLATFORM_PASSWORD' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

-- 3. Grant schema usage & default privileges for Alembic-created tables
GRANT USAGE ON SCHEMA public TO rag_app, rag_platform_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO rag_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_platform_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO rag_platform_admin;
