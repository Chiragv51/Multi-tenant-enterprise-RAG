# Sprint 1 Demo Walkthrough (3-Minute Script)

**Demo Goal:** Demonstrate the security, tenant isolation, and authorization capabilities built during Sprint 1 for MedInsure Labs' Multi-Tenant Enterprise RAG Platform.

---

## Minute 1: Two Tenants, Authentication & JWT Generation

### 1. Highlight Seeded Enterprise Tenants
Explain that the platform supports multiple isolated tenants within a shared PostgreSQL database. Show the two active seed tenants:
- **Tenant A:** `CityCare` (Healthcare provider)
- **Tenant B:** `SecureLife` (Insurance carrier)

Each tenant has pre-configured administrative and operational accounts:
```bash
docker exec rag_postgres psql -U rag_user -d rag_enterprise_db -c \
  "SELECT t.name, u.email, u.role FROM users u JOIN tenants t ON u.tenant_id = t.id WHERE t.name IN ('CityCare', 'SecureLife') ORDER BY t.name LIMIT 6;"
```

### 2. Demonstrate Authentication & JWT Issuance
Demonstrate generating a JWT access token for Tenant A (`admin@citycare.org`):
```bash
curl -X POST http://localhost:8000/v1/auth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=admin@citycare.org&password=CityCareSecurePassword123!&tenant=CityCare"
```
*Point out:*
- The response returns a signed JWT containing claims: `sub`, `user_id`, `tenant_id`, `role`, and `groups`.
- The backend verifies credentials using salted bcrypt, with strict protection against 72-byte truncation attacks.

---

## Minute 2: Tenant Context & PostgreSQL Row-Level Security (RLS)

### 1. Transaction-Local Tenant Context
Explain how incoming requests are authenticated and isolated:
- `TenantMiddleware` decodes and verifies the JWT against authoritative database state.
- Database dependencies execute `SELECT set_config('app.tenant_id', :tenant_id, true)`.
- Setting `is_local=true` ensures the tenant context is strictly bound to the active transaction and automatically wiped upon commit or rollback.

### 2. Demonstrate Cross-Tenant Isolation
Show how the application runtime role (`rag_app`) is subject to PostgreSQL RLS:
1. **Query as Tenant A:** Returns only `CityCare` documents.
   ```bash
   curl -X GET http://localhost:8000/v1/documents \
     -H "Authorization: Bearer <TENANT_A_JWT>"
   ```
2. **Attempt Cross-Tenant Access:**
   - Even if Tenant A injects an explicit `X-Tenant-ID: <TENANT_B_ID>` header, the middleware rejects header spoofing and derives tenant context solely from the cryptographically verified JWT.
   - If Tenant A attempts to fetch Tenant B's document by ID (`GET /v1/documents/<TENANT_B_DOC_ID>`), the endpoint returns **404 Not Found** because RLS hides Tenant B's rows at the database engine level.
3. **No-Context Queries Fail Closed:**
   - Any query executed without an established tenant context returns **zero rows**.

---

## Minute 3: Least-Privilege Roles & T5 Security Test Suite

### 1. Database Role Boundaries
Highlight role segregation in PostgreSQL:
- **`rag_app`:** `NOSUPERUSER`, `NOBYPASSRLS`. Cannot modify the `tenants` table and cannot alter schema.
- **`rag_platform_admin`:** Least-privilege role limited exclusively to `tenants` management; completely barred from reading confidential tenant documents and chunks.
- **`rag_user`:** Migration owner completely segregated from FastAPI runtime dependency injection.

### 2. Run the Security Test Suite Live
Run the dedicated T5 security test suite to show automated proof of all security assertions:
```bash
pytest -v tests/security/test_t5_database_isolation.py
```
*Key assertions verified live:*
- `test_all_tenant_scoped_tables_have_rls_and_force_rls`: All 9 tables enforce FORCE RLS.
- `test_runtime_role_rag_app_privileges_and_non_ownership`: Runtime role cannot bypass RLS.
- `test_cross_tenant_read_isolation`: Zero cross-tenant data leaks.
- `test_cross_tenant_write_isolation_insert_update_delete`: Cross-tenant inserts, updates, and deletes fail.

**Conclusion:** Sprint 1 delivers enterprise-grade, kernel-enforced multi-tenant isolation ready for the ingestion and retrieval pipelines.
