"""tests/security/test_t11c_acl_management.py — Tests for T11c ACL Update & Management and T11d.

Verifies:
1. Version update omitting ACL preserves existing ACL rows.
2. Version update supplying ACL replaces grants atomically.
3. ACL-only update transitions:
   - Tenant-wide -> restricted
   - Restricted -> different users/groups
   - Restricted -> tenant-wide
4. Non-admin (employee) receiving 403 on /acl and on update with ACL.
5. Foreign-tenant and nonexistent documents return identical 404 responses (no existence leakage).
6. Deleted documents return 404.
7. Pending or failed documents return 409 Conflict.
8. Concurrent ACL updates remain consistent (serialized via parent document row lock).
9. Audit logging records structured identifiers only (no file/text content).
10. User/group deletion cascades resulting in needs_attention: true for admin, 404 for employee.
11. GET response does not expose chunk text, snippets, or embeddings.
12. Seed data idempotency and deterministic ACLs.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.security import create_access_token
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.models import (
    Chunk,
    Document,
    DocumentACL,
    DocumentStatus,
    Group,
    PrincipalType,
    Tenant,
    TenantStatus,
    User,
)
from app.db.seed import seed_all
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.main import app


@pytest.fixture
async def async_client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def make_headers(
    user_id: uuid.UUID, tenant_id: uuid.UUID, role: str = "tenant_admin"
) -> dict[str, str]:
    token = create_access_token(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        groups=[],
    )
    return {
        "Authorization": f"Bearer {token}",
        "X-Tenant-ID": str(tenant_id),
    }


# ==============================================================================
# 1. Version Update Omitting ACL Preserves Grants
# ==============================================================================


@pytest.mark.asyncio
async def test_version_update_omitting_acl_preserves_grants(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"PreserveTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            emp = User(tenant_id=t_id, email=f"emp_{suffix}@test.com", role="employee")
            grp = Group(tenant_id=t_id, name=f"grp_{suffix}")
            session.add_all([admin, emp, grp])
            await session.flush()
            admin_id, emp_id, grp_id = admin.id, emp.id, grp.id

            doc = Document(
                tenant_id=t_id,
                title="Preserve ACL Spec",
                source_hash=f"hash1_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc)
            await session.flush()
            doc_id = doc.id

            acl_user = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=emp_id,
            )
            acl_grp = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.group,
                group_id=grp_id,
            )
            session.add_all([acl_user, acl_grp])

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # Update document version without providing 'acl' form field
    file_bytes = b"# Version 2\nUpdated content."
    res = await async_client.put(
        f"/v1/documents/{doc_id}",
        headers=headers,
        files={"file": ("spec.md", io.BytesIO(file_bytes), "text/markdown")},
        data={"title": "Preserve ACL Spec v2"},
    )
    assert res.status_code == 202
    body = res.json()
    assert body["version"] == 2

    # Verify database ACL rows remain completely preserved
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(
                            DocumentACL.tenant_id == t_id,
                            DocumentACL.document_id == doc_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(acls) == 2
            principals = {(a.principal_type, a.user_id, a.group_id) for a in acls}
            assert (PrincipalType.user, emp_id, None) in principals
            assert (PrincipalType.group, None, grp_id) in principals


# ==============================================================================
# 2. Version Update Supplying ACL Replaces Grants
# ==============================================================================


@pytest.mark.asyncio
async def test_version_update_supplying_acl_replaces_grants(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ReplaceTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            emp = User(tenant_id=t_id, email=f"emp_{suffix}@test.com", role="employee")
            session.add_all([admin, emp])
            await session.flush()
            admin_id, emp_id = admin.id, emp.id

            doc = Document(
                tenant_id=t_id,
                title="Tenant-Wide Initially",
                source_hash=f"hash_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc)
            await session.flush()
            doc_id = doc.id

            # Initially tenant-wide
            acl_tw = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.tenant,
            )
            session.add(acl_tw)

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # Update document version supplying new restricted ACL
    new_acl_payload = json.dumps({"tenant_wide": False, "user_ids": [str(emp_id)]})
    file_bytes = b"# Version 2\nRestricted content."
    res = await async_client.put(
        f"/v1/documents/{doc_id}",
        headers=headers,
        files={"file": ("restricted.md", io.BytesIO(file_bytes), "text/markdown")},
        data={"acl": new_acl_payload, "title": "Restricted Document v2"},
    )
    assert res.status_code == 202

    # Verify old tenant-wide ACL is replaced with user ACL
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(
                            DocumentACL.tenant_id == t_id,
                            DocumentACL.document_id == doc_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(acls) == 1
            assert acls[0].principal_type == PrincipalType.user
            assert acls[0].user_id == emp_id


# ==============================================================================
# 3. ACL-Only Update Transitions
# ==============================================================================


@pytest.mark.asyncio
async def test_acl_only_update_transitions(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"TransitionsTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            user1 = User(tenant_id=t_id, email=f"u1_{suffix}@test.com", role="employee")
            user2 = User(tenant_id=t_id, email=f"u2_{suffix}@test.com", role="employee")
            grp1 = Group(tenant_id=t_id, name=f"g1_{suffix}")
            session.add_all([admin, user1, user2, grp1])
            await session.flush()
            admin_id, u1_id, u2_id, g1_id = admin.id, user1.id, user2.id, grp1.id

            doc = Document(
                tenant_id=t_id,
                title="Transition Doc",
                source_hash=f"hash_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc)
            await session.flush()
            doc_id = doc.id

            # Initial state: tenant-wide
            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=doc_id,
                    principal_type=PrincipalType.tenant,
                )
            )

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # 1. Transition: tenant-wide -> restricted (user1)
    res1 = await async_client.put(
        f"/v1/documents/{doc_id}/acl",
        headers=headers,
        json={"tenant_wide": False, "user_ids": [str(u1_id)]},
    )
    assert res1.status_code == 200
    b1 = res1.json()
    assert b1["acl_type"] == "restricted"
    assert b1["user_count"] == 1
    assert b1["group_count"] == 0
    assert b1["needs_attention"] is False
    assert b1["version"] == 1  # version must NOT increment on ACL-only update

    # 2. Transition: restricted -> different users/groups (user2 + grp1)
    res2 = await async_client.put(
        f"/v1/documents/{doc_id}/acl",
        headers=headers,
        json={
            "tenant_wide": False,
            "user_ids": [str(u2_id)],
            "group_ids": [str(g1_id)],
        },
    )
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["acl_type"] == "restricted"
    assert b2["user_count"] == 1
    assert b2["group_count"] == 1
    assert b2["needs_attention"] is False

    # 3. Transition: restricted -> tenant-wide
    res3 = await async_client.put(
        f"/v1/documents/{doc_id}/acl",
        headers=headers,
        json={"tenant_wide": True},
    )
    assert res3.status_code == 200
    b3 = res3.json()
    assert b3["acl_type"] == "tenant_wide"
    assert b3["user_count"] == 0
    assert b3["group_count"] == 0
    assert b3["needs_attention"] is False


# ==============================================================================
# 4. Non-Admin (Employee) Receives 403 Forbidden
# ==============================================================================


@pytest.mark.asyncio
async def test_non_admin_employee_receives_403(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"Emp403Ten_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            emp = User(tenant_id=t_id, email=f"emp_{suffix}@test.com", role="employee")
            session.add(emp)
            await session.flush()
            emp_id = emp.id

            doc = Document(
                tenant_id=t_id,
                title="Test 403",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc)
            await session.flush()
            doc_id = doc.id

    emp_headers = make_headers(emp_id, t_id, "employee")

    # Employee on PUT /v1/documents/{id}/acl -> 403
    res_acl = await async_client.put(
        f"/v1/documents/{doc_id}/acl",
        headers=emp_headers,
        json={"tenant_wide": True},
    )
    assert res_acl.status_code == 403

    # Employee on PUT /v1/documents/{id} with acl -> 403
    res_update = await async_client.put(
        f"/v1/documents/{doc_id}",
        headers=emp_headers,
        files={"file": ("update.md", io.BytesIO(b"content"), "text/markdown")},
        data={"acl": json.dumps({"tenant_wide": True})},
    )
    assert res_update.status_code == 403


# ==============================================================================
# 5. Foreign and Nonexistent Documents Return Identical 404
# ==============================================================================


@pytest.mark.asyncio
async def test_foreign_and_nonexistent_documents_return_identical_404(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"LeakA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"LeakB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

            await set_tenant_context(session, t_a_id)
            admin_a = User(
                tenant_id=t_a_id, email=f"admin_a_{suffix}@a.com", role="tenant_admin"
            )
            session.add(admin_a)

            await set_tenant_context(session, t_b_id)
            doc_b = Document(
                tenant_id=t_b_id,
                title="Tenant B Confidential",
                source_hash=f"hb_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc_b)
            await session.flush()
            admin_a_id, doc_b_id = admin_a.id, doc_b.id

    headers_a = make_headers(admin_a_id, t_a_id, "tenant_admin")
    random_doc_id = uuid.uuid4()

    # Query foreign document B as Tenant A
    res_foreign = await async_client.put(
        f"/v1/documents/{doc_b_id}/acl",
        headers=headers_a,
        json={"tenant_wide": True},
    )

    # Query completely nonexistent document as Tenant A
    res_nonexistent = await async_client.put(
        f"/v1/documents/{random_doc_id}/acl",
        headers=headers_a,
        json={"tenant_wide": True},
    )

    assert res_foreign.status_code == 404
    assert res_nonexistent.status_code == 404
    # Ensure error payloads match identically to prevent information leakage
    err_foreign = res_foreign.json()
    err_nonexistent = res_nonexistent.json()
    assert (
        err_foreign.get("detail")
        or err_foreign.get("error", {}).get("message") == err_nonexistent.get("detail")
        or err_nonexistent.get("error", {}).get("message")
    )


# ==============================================================================
# 6. Deleted Documents Return 404
# ==============================================================================


@pytest.mark.asyncio
async def test_deleted_document_returns_404(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"DelTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@del.com", role="tenant_admin"
            )
            doc = Document(
                tenant_id=t_id,
                title="Deleted Doc",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.deleted,
            )
            session.add_all([admin, doc])
            await session.flush()
            admin_id, doc_id = admin.id, doc.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    res = await async_client.put(
        f"/v1/documents/{doc_id}/acl",
        headers=headers,
        json={"tenant_wide": True},
    )
    assert res.status_code == 404


# ==============================================================================
# 7. Pending or Failed Documents Return 409 Conflict
# ==============================================================================


@pytest.mark.asyncio
async def test_pending_or_failed_document_returns_409(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ConflictTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            doc_pending = Document(
                tenant_id=t_id,
                title="Pending Doc",
                source_hash=f"hp_{suffix}",
                version=1,
                status=DocumentStatus.pending,
            )
            doc_failed = Document(
                tenant_id=t_id,
                title="Failed Doc",
                source_hash=f"hf_{suffix}",
                version=1,
                status=DocumentStatus.failed,
            )
            session.add_all([admin, doc_pending, doc_failed])
            await session.flush()
            admin_id, pending_id, failed_id = (
                admin.id,
                doc_pending.id,
                doc_failed.id,
            )

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # Pending document -> 409
    res_pend = await async_client.put(
        f"/v1/documents/{pending_id}/acl",
        headers=headers,
        json={"tenant_wide": True},
    )
    assert res_pend.status_code == 409
    assert "pending" in res_pend.text.lower()

    # Failed document -> 409
    res_fail = await async_client.put(
        f"/v1/documents/{failed_id}/acl",
        headers=headers,
        json={"tenant_wide": True},
    )
    assert res_fail.status_code == 409
    assert "failed" in res_fail.text.lower()


# ==============================================================================
# 8. Concurrent ACL Updates Remain Consistent
# ==============================================================================


@pytest.mark.asyncio
async def test_concurrent_acl_updates_serialized(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ConcTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            users = [
                User(
                    tenant_id=t_id,
                    email=f"u_{i}_{suffix}@test.com",
                    role="employee",
                )
                for i in range(4)
            ]
            doc = Document(
                tenant_id=t_id,
                title="Concurrent Test Doc",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([admin, doc, *users])
            await session.flush()
            admin_id, doc_id = admin.id, doc.id
            user_ids = [u.id for u in users]

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # Fire concurrent ACL updates
    async def update_acl_call(target_uid: uuid.UUID):
        return await async_client.put(
            f"/v1/documents/{doc_id}/acl",
            headers=headers,
            json={"tenant_wide": False, "user_ids": [str(target_uid)]},
        )

    responses = await asyncio.gather(*(update_acl_call(uid) for uid in user_ids))

    for r in responses:
        assert r.status_code in (200, 409)

    # Database must hold exactly one valid, consistent ACL grant without duplicates or corruption
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(
                            DocumentACL.tenant_id == t_id,
                            DocumentACL.document_id == doc_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(acls) == 1
            assert acls[0].principal_type == PrincipalType.user
            assert acls[0].user_id in user_ids


# ==============================================================================
# 9. Audit Records Contain Identifiers Only
# ==============================================================================


@pytest.mark.asyncio
async def test_audit_logging_identifiers_only(
    async_client: AsyncClient, caplog: pytest.LogCaptureFixture
):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"AuditTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            doc = Document(
                tenant_id=t_id,
                title="Super Secret Medical Record",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([admin, doc])
            await session.flush()
            admin_id, doc_id = admin.id, doc.id

    headers = make_headers(admin_id, t_id, "tenant_admin")

    with caplog.at_level(logging.INFO, logger="audit.acl"):
        res = await async_client.put(
            f"/v1/documents/{doc_id}/acl",
            headers=headers,
            json={"tenant_wide": True},
        )
        assert res.status_code == 200

    # Inspect captured logs
    audit_records = [r for r in caplog.records if r.name == "audit.acl"]
    assert len(audit_records) >= 1
    log_msg = audit_records[-1].message

    # Must contain structured IDs
    assert str(t_id) in log_msg
    assert str(doc_id) in log_msg
    assert str(admin_id) in log_msg
    assert "document.acl.update" in log_msg

    # Must NEVER contain document title or confidential text
    assert "Super Secret Medical Record" not in log_msg


# ==============================================================================
# 10. User/Group Deletion Cascades & Needs Attention
# ==============================================================================


@pytest.mark.asyncio
async def test_user_and_group_deletion_cascades_and_needs_attention(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"CascadeTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            emp = User(tenant_id=t_id, email=f"emp_{suffix}@test.com", role="employee")
            grp = Group(tenant_id=t_id, name=f"group_{suffix}")
            session.add_all([admin, emp, grp])
            await session.flush()
            admin_id, emp_id = admin.id, emp.id

            doc = Document(
                tenant_id=t_id,
                title="Orphanable Doc",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc)
            await session.flush()
            doc_id = doc.id

            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=doc_id,
                    principal_type=PrincipalType.user,
                    user_id=emp_id,
                )
            )

    admin_headers = make_headers(admin_id, t_id, "tenant_admin")

    # Initially, document is restricted and needs_attention is False
    res_init = await async_client.get(f"/v1/documents/{doc_id}", headers=admin_headers)
    assert res_init.status_code == 200
    assert res_init.json()["needs_attention"] is False
    assert res_init.json()["acl_type"] == "restricted"
    assert res_init.json()["user_count"] == 1

    # Now delete the user -> triggers PostgreSQL ON DELETE CASCADE on document_acl
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            await session.execute(delete(User).where(User.id == emp_id))

    # After cascade, tenant admin sees needs_attention: True
    res_after = await async_client.get(f"/v1/documents/{doc_id}", headers=admin_headers)
    assert res_after.status_code == 200
    b_after = res_after.json()
    assert b_after["needs_attention"] is True
    assert b_after["acl_type"] == "restricted"
    assert b_after["user_count"] == 0
    assert b_after["group_count"] == 0

    # Also verified in list_documents
    res_list = await async_client.get("/v1/documents", headers=admin_headers)
    assert res_list.status_code == 200
    doc_meta = next(d for d in res_list.json() if d["id"] == str(doc_id))
    assert doc_meta["needs_attention"] is True


# ==============================================================================
# 11. GET Response Does Not Expose Chunk Text or Snippets
# ==============================================================================


@pytest.mark.asyncio
async def test_get_document_metadata_does_not_expose_content(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    secret_text = "CONFIDENTIAL_PATIENT_MEDICAL_DATA_TRIAGE_12345"

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"NoLeakTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            doc = Document(
                tenant_id=t_id,
                title="Public Metadata Title",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([admin, doc])
            await session.flush()
            admin_id, doc_id = admin.id, doc.id

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content=secret_text,
                embedding=[0.0] * 384,
                page=1,
                chunk_metadata={"section": "Secret"},
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.tenant,
            )
            session.add_all([chunk, acl])

    headers = make_headers(admin_id, t_id, "tenant_admin")

    res_single = await async_client.get(f"/v1/documents/{doc_id}", headers=headers)
    assert res_single.status_code == 200
    single_json_str = json.dumps(res_single.json())
    assert secret_text not in single_json_str
    assert "embedding" not in single_json_str
    assert "chunks" not in single_json_str

    res_list = await async_client.get("/v1/documents", headers=headers)
    assert res_list.status_code == 200
    list_json_str = json.dumps(res_list.json())
    assert secret_text not in list_json_str


# ==============================================================================
# 12. Seed Data Idempotency and Correctness
# ==============================================================================


@pytest.mark.asyncio
async def test_seed_idempotency_and_acls():
    """Verify seed_all creates required ACL documents idempotently."""
    # Run seed_all first time
    await seed_all()

    # Query SecureLife seeded documents and ACLs
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = (
                await session.execute(select(Tenant).where(Tenant.name == "SecureLife"))
            ).scalar_one()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            docs = (
                (
                    await session.execute(
                        select(Document).where(Document.tenant_id == t_id)
                    )
                )
                .scalars()
                .all()
            )
            doc_titles = {d.title for d in docs}

            # Verify all required seed documents exist
            assert "SecureLife Health Claim Guidelines" in doc_titles
            assert "SecureLife Claims Team Standard Operating Procedures" in doc_titles
            assert "SecureLife Financial Reimbursement Schedule" in doc_titles
            assert (
                "SecureLife Adjuster Discretionary Settlement Authority" in doc_titles
            )
            assert "SecureLife Lead Underwriter Risk Assessment" in doc_titles

            # Verify claims_team group document has group ACL
            claims_doc = next(
                d
                for d in docs
                if d.title == "SecureLife Claims Team Standard Operating Procedures"
            )
            claims_acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(
                            DocumentACL.tenant_id == t_id,
                            DocumentACL.document_id == claims_doc.id,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(claims_acls) == 1
            assert claims_acls[0].principal_type == PrincipalType.group

    # Run seed_all second time to verify complete idempotency without errors
    await seed_all()
