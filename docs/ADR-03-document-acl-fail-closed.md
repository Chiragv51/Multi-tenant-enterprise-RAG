# ADR-03: Document ACL Fail-Closed Visibility Semantics

## Status
Accepted

## Context
In a multi-tenant enterprise RAG system, document access control must be strictly enforced at the database retrieval level. Documents are scoped to a tenant (`tenant_id`), but within a tenant, fine-grained access control is managed via `document_acl` entries.

An entry in `document_acl` specifies a `principal_type`:
- `tenant`: The document is accessible to all users of that tenant.
- `user`: The document is accessible only to the specified `user_id`.
- `group`: The document is accessible to any user who is a member of the specified `group_id` (via `user_groups`).

The central security question is: **What happens when a document has zero ACL entries in `document_acl`?**

## Decision
We enforce a **strict fail-closed** visibility policy:
1. **Zero ACL Entries = Invisible**: If a document has no corresponding rows in `document_acl`, it is treated as private/unshared. Neither general tenant members nor group members can retrieve or view it. Only a direct owner or administrative bypass (if explicitly specified by policy) or explicit ACL grant permits visibility. By default, queries matching visible documents for a standard requester will return empty results if no ACL rows exist.
2. **Explicit Grant Required**: Visibility requires at least one matching ACL rule:
   - `principal_type = 'tenant'` (tenant-wide access), OR
   - `principal_type = 'user' AND user_id = :current_user_id`, OR
   - `principal_type = 'group' AND group_id IN (SELECT group_id FROM user_groups WHERE tenant_id = :tenant_id AND user_id = :current_user_id)`
3. **Defense-in-Depth Enforcement**:
   - The document retrieval query implemented in ticket **T12** MUST include the explicit ACL join/filter.
   - Any query omitting the ACL check would violate this ADR and constitute a security vulnerability.

## Consequences
- Prevents accidental exposure of newly created, partially ingested, or misconfigured documents.
- Ingestion and document creation workflows must explicitly insert an ACL entry (e.g., `principal_type='user'` for the uploader or `principal_type='tenant'` for public documents) to make the document searchable.

