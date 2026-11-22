# Sprint 1 Review Notes

**Project:** Multi-Tenant Enterprise Knowledge Search (RAG) Platform
**Sprint Focus:** Core Infrastructure, Multi-Tenant Architecture, Database Isolation & Security Hardening
**Date:** November 2026
**Status:** Completed

---

## 1. Completed Work

- **T1: Foundation & Infrastructure Setup:**
  - Automated Docker Compose orchestration for PostgreSQL 16 + `pgvector`, Redis 7, MinIO, and FastAPI.
  - Project configuration with Hatchling, Ruff, Black, and Pytest.
- **T2: Relational Schema & Database Migrations:**
  - Alembic migrations for tenant-scoped core entities: `tenants`, `users`, `groups`, `user_groups`, `documents`, `chunks`, `document_acls`, `api_keys`, and `usage_events`.
  - Migration smoke tests verifying full upgrade -> downgrade -> upgrade cycles.
- **T3: Authentication & JWT Authorization:**
  - Secure bcrypt password hashing with 72-byte truncation protections.
  - JWT creation and verification with authoritative database user re-verification.
  - Constant-time comparison for API keys with SHA-256 hashing.
- **T4: Tenant Isolation & Document ACL Authorization:**
  - PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`) across all 9 tenant-scoped tables.
  - Fail-closed document metadata access control list (ADR-03).
  - Centralized tenant-admin authorization dependencies (`require_tenant_admin_only`).
- **T5: Security Test Suite & Architectural Hardening:**
  - Elevated database session isolation (`AsyncAdminSessionLocal` segregated to `app/db/admin_session.py`).
  - Separation of runtime roles: `rag_app` (DML only, non-owner, NOBYPASSRLS) and `rag_platform_admin` (least-privilege tenant administration).
  - Consolidated security test suite verifying catalog RLS, cross-tenant read/write isolation, API authorization attacks, and sabotage test validations.
  - Dedicated `security-test` CI pipeline job in GitHub Actions.

---

## 2. Core Security Guarantees

1. **Kernel-Level Tenant Isolation:**
   - Every tenant table enforces PostgreSQL RLS policies checking `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`.
   - `FORCE ROW LEVEL SECURITY` is applied to every table, ensuring RLS cannot be bypassed even by table owners.
2. **Fail-Closed Queries Without Context:**
   - Database queries executed without setting `app.tenant_id` return 0 rows.
   - API endpoints fail closed (HTTP 401/403) if JWT claims or tenant context are missing, invalid, or forged.
3. **Transaction-Local Context Lifecycle:**
   - `set_config('app.tenant_id', :id, true)` binds tenant context strictly to the transaction boundary.
   - Pooled connections returning to SQLAlchemy's pool cannot leak tenant identity across requests.
4. **Least-Privilege Database Boundaries:**
   - Application requests execute under `rag_app` (`NOSUPERUSER`, `NOBYPASSRLS`, revoked from modifying `tenants`).
   - Platform administration uses `rag_platform_admin`, with zero access to documents, chunks, or user data.

---

## 3. Test Results Summary

- **Total Test Suite:** 188 passed, 1 expected failure (`xfail`) in 548.96s.
- **Security Test Suite:** 86 passed, 1 expected failure (`xfail`) in 412.10s.
- **Static Code Quality:**
  - `ruff check .`: 0 errors / clean.
  - `black --check .`: 100% formatted / clean.

---

## 4. Known Limitations & Expected Failures (`xfail`)

- **`test_b6_document_with_no_acl_is_invisible` (xfail):**
  - Document retrieval currently tests metadata filtering; the fine-grained search and chunk retrieval query with full document ACL join will be delivered in **Ticket T12** (Retrieval Pipeline). Documented in ADR-03.

---

## 5. Remaining Operational Tasks for Sprint Close

1. **GitHub Branch Protection Enforcement:**
   - Configure branch protection rule on `main` in GitHub repository settings to require `security-test`, `test`, and `lint` status checks before merge.
2. **Clean-Clone CI / Verification:**
   - Validate full clean checkout from a bare environment.
