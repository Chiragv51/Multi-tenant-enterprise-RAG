# ADR 010: Tenant Root Catalog Isolation Model

## Status
Accepted

## Context
The Multi-Tenant Enterprise Knowledge Search platform maintains two fundamentally different categories of data:
1. **Tenant-Scoped Data:** Data entities owned by a specific tenant (`users`, `groups`, `user_groups`, `documents`, `document_acl`, `chunks`, `ingestion_jobs`, `api_keys`, `usage_events`). Every one of these tables contains a mandatory `tenant_id UUID` column and is protected by PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`).
2. **Platform Root Catalog (`tenants`):** The global catalog of enterprise tenants registered on the platform. It defines tenant metadata (name, status, subscription tier, rate limits, creation timestamps).

We required an architectural policy defining how the `tenants` table is isolated, queried, and mutated without introducing security bypasses or leaking tenant data.

## Architectural Decision

### 1. Root Catalog Nature (No `tenant_id` Column)
The `tenants` table represents the root entity from which all tenant identifiers originate (`tenants.id`). Consequently, `tenants` does not possess a `tenant_id` foreign key column and does NOT use PostgreSQL Row-Level Security (RLS). RLS policies rely on matching `table.tenant_id = current_setting('app.tenant_id')::uuid`; applying such a policy to the root catalog table would create an invalid self-referential paradox.

### 2. Runtime Application Role Boundary (`rag_app`)
- **SELECT-Only Access:** The application runtime database user (`rag_app`), under which all normal API requests execute, is granted strictly `SELECT` permissions on the `tenants` table.
- **Revoked Mutations:** `rag_app` is explicitly revoked from `INSERT`, `UPDATE`, and `DELETE` on `tenants`.
- **Tenant Context Resolution:** During API authentication, `rag_app` queries `tenants` by `id` solely to verify tenant existence and check status (`active`, `suspended`, `pending`).
- **No Cross-Tenant Information Leakage:** Application endpoints never expose or list all tenants to non-platform actors.

### 3. Tenant Mutations via Platform Administration Boundary
- **Isolated Mutation Path:** Tenant creation, plan modifications, suspension, and deletions occur exclusively through authorized platform administration workflows.
- **Role Isolation:** Mutations on `tenants` require either:
  - The dedicated `rag_platform_admin` database role (which has `SELECT`, `INSERT`, `UPDATE` on `tenants` but is completely revoked from accessing documents, chunks, ACLs, and usage data).
  - Privileged migration/administrative sessions (`AsyncAdminSessionLocal`) used strictly during database provisioning, seed initialization, and migrations.

### 4. Enforcement via AST Architectural Boundary Tests (T5)
To ensure developers do not accidentally import or use elevated database sessions (`AsyncAdminSessionLocal`) within runtime API route handlers:
- An Abstract Syntax Tree (AST) test (`tests/security/test_t5_architectural_boundaries.py`) inspects all files under `app/api/`.
- If any API module imports or references `AsyncAdminSessionLocal` or `rag_user` credentials, the test fails automatically.
- Runtime API routes must depend exclusively on `get_current_tenant_db` (`AsyncSessionLocal`), which enforces the unprivileged `rag_app` database role and mandatory `app.tenant_id` session settings.

### 5. Contrast: `tenants` vs. Nine Tenant-Scoped RLS Tables

| Dimension | `tenants` Table | Nine Tenant-Scoped Tables |
|---|---|---|
| **Tables** | `tenants` | `users`, `groups`, `user_groups`, `documents`, `document_acl`, `chunks`, `ingestion_jobs`, `api_keys`, `usage_events` |
| **`tenant_id` Column** | None (`id` is primary key) | Mandatory `tenant_id UUID NOT NULL` |
| **Row-Level Security** | Disabled (Root catalog) | `ENABLE RLS` + `FORCE RLS` + restrictive policies |
| **`rag_app` Privileges** | `SELECT` only | `SELECT`, `INSERT`, `UPDATE`, `DELETE` |
| **Context Isolation** | Application routing / JWT verification | PostgreSQL kernel-enforced `current_setting('app.tenant_id')` |
| **Session Boundary** | Evaluated during auth middleware | Bound to per-request transaction via `set_tenant_context` |

## Consequences
- The architectural isolation boundary remains impermeable. Runtime tenant operations cannot tamper with the tenant catalog or escalate privileges.
- Automated AST tests protect against architectural drift in CI/CD.

