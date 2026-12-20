# ADR 009: Document Access Control (ACL) Architecture

## Status
Accepted

## Context
In a multi-tenant enterprise Retrieval-Augmented Generation (RAG) platform, enterprise clients require fine-grained access control to prevent unauthorized internal users within the same tenant from retrieving sensitive documents (e.g. executive compensation, medical records, claims investigations). While Row-Level Security (RLS) guarantees complete cryptographic and relational isolation between distinct tenants (ADR 006), intra-tenant document authorization requires an access control list (ACL) model that supports:
1. Tenant-wide documents accessible to all employees of the tenant.
2. Restricted documents restricted strictly to designated user principals or group principals.
3. Rapid ACL modifications without invalidating vector embeddings or re-running expensive ingestion pipelines.

## Architectural Decisions

### D3 — ACL Source of Truth and Non-Denormalization
- **Single Source of Truth:** Document access control entries reside exclusively in the normalized `document_acl` table.
- **Zero Denormalization into Chunks:** Vector embeddings and text chunks in the `chunks` table do NOT store ACL lists, user IDs, or group IDs. Storing ACLs on chunks would lead to data inconsistencies upon user/group permission changes and require updating thousands of chunk records whenever an ACL changes.
- **Pre-Filtering in Vector Retrieval (T12 Requirement):** Access filtering must be evaluated during vector similarity search using SQL `JOIN` or `EXISTS` subqueries against `document_acl` in PostgreSQL pgvector. Post-filtering (filtering results in application memory after vector search) is strictly prohibited as it leaks presence through top-k truncation and degrades retrieval quality.
- **Scope Boundary:** T11 implements the database schema, validations, and management endpoints; T11 does NOT implement retrieval filtering (which belongs to T12).

### D4 — Tenant Administrator Scope & Content Privacy
- **Metadata Management:** Tenant administrators (`tenant_admin`) possess authority to view document management metadata, upload documents, delete documents, and update ACL grants.
- **No Automatic Retrieval Content Bypass:** Being a tenant administrator does NOT automatically grant access to search, retrieve, or inspect confidential document content. If a document is restricted to specific users or groups, an administrator who is not a designated principal must not bypass ACL rules during retrieval.
- **Retrieval Enforcement:** Concrete retrieval-time ACL enforcement is delegated to T12.

### D5 — Document ACL Lifecycle
- **Document-Level Ownership:** ACL rules attach to the parent `Document` entity, not to individual versions.
- **Version Updates (T10 Integration):** When uploading a new document version via `PUT /v1/documents/{document_id}` or `POST /v1/documents/{document_id}/update`:
  - If `acl` is omitted: All existing ACL grants are preserved intact.
  - If `acl` is supplied: Existing ACL grants are replaced atomically in the same database transaction.
- **ACL-Only Updates (T11c Endpoint):** The dedicated `PUT /v1/documents/{document_id}/acl` endpoint modifies ACL grants without requiring file re-upload, re-parsing, or re-embedding. Chunks, source hashes, document version numbers, and object storage paths remain unchanged.

---

## Detailed Design Considerations

### 1. Database-Enforced Exclusivity Trigger
- **Tenant-Wide vs Restricted Exclusivity:** A document cannot have both tenant-wide access (`principal_type = 'tenant'`) and restricted access (`principal_type IN ('user', 'group')`) simultaneously.
- **Concurrency-Safe Trigger:** A PostgreSQL trigger (`trg_document_acl_mutual_exclusivity`) executes `BEFORE INSERT OR UPDATE` on `document_acl`. To prevent race conditions between concurrent transactions, the trigger acquires a row lock on the parent document (`SELECT id FROM documents WHERE tenant_id = NEW.tenant_id AND id = NEW.document_id FOR UPDATE`) before verifying exclusivity.
- **Partial Unique Indexes:** Partial unique indexes (`uq_document_acl_tenant`, `uq_document_acl_user`, `uq_document_acl_group`) prevent duplicate grant rows for the same principal on a document.

### 2. Principal Validation & Generic Error Handling
- **Tenant Verification:** Before applying ACL rows, the application verifies that all specified `user_ids` and `group_ids` belong to the active `tenant_id`.
- **Information Leakage Prevention:** Any attempt to grant access to nonexistent principals or principals from another tenant returns an identical generic error response:
  - **Status Code:** HTTP 422 Unprocessable Entity
  - **Detail:** `"Invalid ACL specification: one or more principals do not exist."`
  This guarantees that malicious callers cannot enumerate valid user or group UUIDs across tenants.

### 3. Deletion Cascades & `needs_attention` Metadata Flag
- **Composite Foreign Key Cascades:** The `document_acl` table carries composite foreign keys to `users` and `groups`:
  - `(tenant_id, user_id) REFERENCES users(tenant_id, id) ON DELETE CASCADE`
  - `(tenant_id, group_id) REFERENCES groups(tenant_id, id) ON DELETE CASCADE`
  When a user or group is deleted, PostgreSQL automatically removes corresponding ACL rows.
- **`needs_attention` Trigger:** If all users and groups granted access to a restricted document are deleted, the document remains in the database with 0 ACL entries.
- **Management Visibility:** In `GET /v1/documents` and `GET /v1/documents/{document_id}`, such documents have `needs_attention: true` and `acl_type: "restricted"`. Tenant administrators can identify orphaned restricted documents and assign new ACLs. Regular employees receive HTTP 404.

### 4. Concurrency & Locking Strategy
- All document ACL mutations (`PUT /v1/documents/{document_id}/acl` and `PUT /v1/documents/{document_id}`) acquire an explicit row lock on the parent document using `SELECT ... FOR UPDATE`.
- Concurrent ACL updates for the same document are strictly serialized, preventing interleaving ACL replacement anomalies.

### 5. Document State Restrictions
- ACL updates are only permitted for documents in the `indexed` status.
- Requests to modify ACLs for documents in `pending` or `failed` state return HTTP 409 Conflict.
- Requests for deleted or foreign-tenant documents return HTTP 404 Not Found without leaking existence.

### 6. Audit Logging
- Successful ACL modifications emit structured audit logs containing exclusively system identifiers:
  - `tenant_id`
  - `document_id`
  - `actor_id`
  - `action` (`document.acl.update`, `document.version_update_with_acl`)
  - `timestamp`
- Audit events never log uploaded file contents, document text, titles, or sensitive principal lists.

