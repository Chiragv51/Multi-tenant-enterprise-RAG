# ADR 006: Multi-Tenant Database Isolation Architecture

## Status
Accepted

## Context
The Multi-Tenant Enterprise Knowledge Search (RAG) platform serves multiple enterprise clients (e.g., healthcare providers, insurance carriers) storing sensitive documents, medical policies, user profiles, and operational logs within a shared infrastructure. Strict tenant isolation is mandatory to prevent cross-tenant data leakage, unauthorized access, and privilege escalation.

In relational databases and vector search engines, data leakage between tenants carries severe legal, compliance (HIPAA, SOC 2), and security risks. We needed to choose an architectural isolation strategy that guarantees non-bypassable boundaries while remaining operationally manageable and cost-effective.

## Options Considered

### Option 1: Application-Level Filtering Only
- **Description:** Every query across repositories and API endpoints explicitly appends `WHERE tenant_id = :current_tenant_id`.
- **Pros:** Conceptually simple to implement; works uniformly across all relational databases.
- **Cons:** Highly vulnerable to developer oversight. A single forgotten `WHERE tenant_id` clause in a complex JOIN, subquery, or new endpoint leaks foreign tenant records across the entire dataset. No database-level fail-safe exists if the application layer has a bug.

### Option 2: Database-per-Tenant or Schema-per-Tenant
- **Description:** Provision a dedicated PostgreSQL database or isolated schema per tenant.
- **Pros:** Strong physical or logical boundaries; accidental cross-tenant SQL joins are impossible.
- **Cons:** High operational overhead. Database migrations must be executed independently across hundreds of databases/schemas; connection pool scaling becomes prohibitively expensive; vector indexes and cross-tenant metrics/analytics cannot be maintained efficiently.

### Option 3: PostgreSQL Row-Level Security (RLS) + Application-Level Filtering (Hybrid Defense-in-Depth)
- **Description:** Shared database and tables with tenant discriminators (`tenant_id`), fortified by native PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`) and transaction-local session context (`app.tenant_id`). The application layer continues to write explicit `WHERE tenant_id` filters, but PostgreSQL RLS acts as an unbypassable kernel-level security barrier.
- **Pros:** Combines strong database-enforced isolation with query optimization; connection pooling is shared; database migrations run once; defense-in-depth ensures that even if an application filter is omitted, the database engine returns zero foreign rows.
- **Cons:** Requires strict database role separation (NOSUPERUSER, NOBYPASSRLS) and rigorous transaction-local context lifecycle management.

## Decision
We chose **Option 3: Defense-in-Depth Hybrid Architecture (PostgreSQL RLS + Application Filtering)**.

### Architectural Blueprint

1. **Schema & Table Hardening:**
   - Every tenant-scoped table containing `tenant_id` (`users`, `groups`, `user_groups`, `documents`, `chunks`, `document_acls`, `api_keys`, `usage_events`) has RLS enabled:
     ```sql
     ALTER TABLE <table_name> ENABLE ROW LEVEL SECURITY;
     ALTER TABLE <table_name> FORCE ROW LEVEL SECURITY;
     ```
   - `FORCE ROW LEVEL SECURITY` ensures policies apply even if queries are executed by the table owner.
   - Standard tenant isolation policy:
     ```sql
     CREATE POLICY tenant_isolation_policy ON <table_name>
         AS RESTRICTIVE
         USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
         WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
     ```

2. **Database Role Separation:**
   - **`rag_user` (Migration & Schema Owner):** Owns all database tables, sequences, and extensions (`pgvector`). Used strictly by Alembic migrations and test fixtures/seeds. Never used for runtime application requests.
   - **`rag_app` (Application Runtime):** Granted `LOGIN`, `NOSUPERUSER`, and `NOBYPASSRLS`. Has DML privileges (`SELECT`, `INSERT`, `UPDATE`, `DELETE`) on tenant tables, but explicitly revoked from modifying `tenants`. Subject unconditionally to RLS.
   - **`rag_platform_admin` (Platform Administration):** Granted `LOGIN`, `NOSUPERUSER`, and `NOBYPASSRLS`. Restricted strictly to `SELECT`, `INSERT`, `UPDATE` on the `tenants` table. Revoked from accessing `documents`, `chunks`, `document_acl`, and `usage_events`.
   - **`AsyncAdminSessionLocal` Isolation:** The elevated `rag_user` session factory is isolated in `app/db/admin_session.py` and completely decoupled from FastAPI request dependency injection.

3. **Transaction-Local Tenant Context:**
   - Tenant context is set per transaction using:
     ```sql
     SELECT set_config('app.tenant_id', :tenant_id, true)
     ```
   - The third argument (`is_local = true`) binds the setting strictly to the current transaction. When the transaction commits or rolls back, PostgreSQL automatically clears `app.tenant_id`.
   - Sessions are managed via `get_current_tenant_db`:
     - Reads verified `TenantContext` from `request.state.tenant_context`.
     - Opens transaction via `async with session.begin():`.
     - Executes `set_tenant_context(session, tenant_id)`.
     - Yields session to endpoint.
     - Commits or rolls back on exit, preventing context leakage across pooled connections.
   - If a query executes without tenant context, `current_setting('app.tenant_id', true)` resolves to NULL, causing `tenant_id = NULL` which returns zero rows (fail-closed).

## Trade-offs and Mitigations
- **Connection Pooling Leakage Risk:** In pooled connections (e.g., SQLAlchemy `AsyncEngine` with `pool_size=30`), a connection returned to the pool could retain session settings if not properly reset.
  *Mitigation:* By enforcing `is_local = true` in `set_config` and wrapping every tenant request inside an explicit `session.begin()` transaction block, transaction boundaries guarantee that `app.tenant_id` does not persist when connections are reused.
- **Fail-Closed Queries Without Context:** A background job or developer querying without setting `app.tenant_id` will receive 0 rows rather than an error.
  *Mitigation:* `get_current_tenant_db` raises HTTP 403 if `request.state.tenant_context` is missing, ensuring endpoints fail immediately before executing queries.
- **Performance Overhead:** Evaluating RLS policies on large scans and joins introduces slight overhead compared to bare queries.
  *Mitigation:* Composite indexes on `(tenant_id, id)` and foreign keys align with RLS policy filters, allowing PostgreSQL's query planner to push down tenant predicates into index scans.
