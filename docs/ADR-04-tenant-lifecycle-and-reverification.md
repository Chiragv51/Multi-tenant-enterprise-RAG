# ADR-04: Tenant Lifecycle & Authentication Re-Verification Architecture

## Status
Accepted

## Context
In a multi-tenant enterprise RAG system, JWT tokens and API keys are issued to allow authentication across requests. However, enterprise multi-tenancy introduces real-time administrative events:
1. Tenants may be suspended (e.g., billing delinquencies or security incidents), scheduled for deletion (`deletion_pending`), or soft-deleted (`deleted`).
2. Users may be deactivated, deleted, or transferred between roles or groups.
3. API keys may be revoked immediately by administrators.

Relying exclusively on cryptographically signed JWT claims or key presence without real-time database validation creates severe security vulnerabilities:
- Stale group claims in a long-lived JWT could allow access to sensitive documents long after an employee's group membership was revoked.
- Users of suspended or deleted tenants could continue querying company data.
- Deleted users whose tokens have not expired could continue accessing the system.

## Decisions

### 1. Tenant Lifecycle State Machine
Tenants follow an explicit lifecycle progression:
- **`active`**: Normal operational status. Users can log in, issue queries, upload documents, and manage API keys.
- **`suspended`**: Temporarily frozen. All authenticated requests (JWT and API key) and login attempts are rejected with **HTTP 403 Forbidden** (or generic **HTTP 401** during login to prevent enumeration).
- **`deletion_pending`**: Marked for asynchronous background cleanup and irreversible purging. Access is forbidden across all routes.
- **`deleted`**: Soft-deleted state. All access is blocked.

### 2. Authentication & Authorization Source of Truth
- **JWT Verification is Two-Stage**:
  1. Cryptographic token signature and expiry validation (`verify_access_token`).
  2. **Authoritative Request-Time Database Re-Verification**: The tenant context middleware verifies against PostgreSQL that:
     - The tenant exists and has `status = 'active'`.
     - The user exists and belongs to the requested `tenant_id`.
     - Current group memberships are queried live from `user_groups` joined with `groups` under transaction-scoped PostgreSQL RLS.
     - The current user role is derived directly from the `users.role` column in the database.
- **Stale Claim Invalidation**: Claims in the JWT (`groups`, `role`) are treated strictly as advisory hints or historical cache; the DB state is authoritative and overrides JWT claims immediately on every request.

### 3. API Key Lifecycle for Inactive Tenants
- API keys authenticate machine credentials.
- In addition to checking `revoked_at IS NULL` and validating the SHA-256 hash against `api_keys`, the middleware checks the parent `tenants` table.
- If the tenant is `suspended`, `deletion_pending`, or `deleted`, requests are immediately rejected with **HTTP 403 Forbidden** (`"Tenant is <status>."`).

### 4. `usage_events.user_id` Historical Reference Semantics
- In `usage_events`, `tenant_id` carries an `ON DELETE RESTRICT` foreign key, ensuring an enterprise tenant cannot be hard-deleted while audit records exist.
- `usage_events.user_id` deliberately carries **no foreign key constraint**. This design ensures that when individual users are removed or GDPR-erased from `users`, historical telemetry, query latency metrics, and billing token expenditure records survive for compliance and financial accounting without dangling foreign key violations or data loss.

## Consequences
- Every authenticated request executes lightweight, indexed lookups to verify identity and tenant health.
- Zero latency window between an administrative revocation (group removal, tenant suspension) and enforcement.
- Safe historical usage and audit accounting.
