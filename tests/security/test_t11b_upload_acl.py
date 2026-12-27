"""tests/security/test_t11b_upload_acl.py — Tests for T11b Upload API + ACL Integration.

Verifies:
1. Tenant-wide upload to POST /v1/documents succeeds with HTTP 202 and creates single tenant-wide ACL row.
2. Restricted upload with valid users and groups succeeds with HTTP 202 and creates matching user/group ACL rows.
3. Missing ACL field on POST /v1/documents returns HTTP 422.
4. Invalid ACL JSON, contradictory mutual exclusivity, or empty restricted list returns HTTP 422.
5. Nonexistent and foreign-tenant principals return the identical generic HTTP 422 error without information disclosure.
6. Cross-tenant document access via GET /v1/documents/{id} returns 404 with identical generic error.
7. Non-authorized role (employee) receives HTTP 403 on POST /v1/documents; tenant_admin succeeds.
8. Document + ACL creation is atomic on database failure (no orphaned document without ACL).
9. Storage failure returns HTTP 500 without database row creation; queue failure cleanly marks document and job failed.
"""

from __future__ import annotations

import io
import json
import uuid
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.security import create_access_token
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.models import (
    Document,
    DocumentACL,
    DocumentStatus,
    Group,
    IngestionJob,
    JobStatus,
    PrincipalType,
    Tenant,
    TenantStatus,
    User,
)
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
# 1. Tenant-wide Upload
# ==============================================================================


@pytest.mark.asyncio
async def test_tenant_wide_upload_succeeds(async_client: AsyncClient):
    """POST /v1/documents with tenant-wide ACL creates Document and 1 tenant-wide DocumentACL row."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"TenWide_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@wide.com", role="tenant_admin"
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    content = b"# Tenant Wide Policy\n\nAll members have read access."
    files = {"file": ("policy.md", io.BytesIO(content), "text/markdown")}
    acl_payload = json.dumps({"tenant_wide": True})
    data = {"acl": acl_payload, "title": "Company Policy"}

    res = await async_client.post(
        "/v1/documents", headers=headers, files=files, data=data
    )
    assert res.status_code == 202
    body = res.json()
    assert "document_id" in body
    assert "job_id" in body
    doc_id = uuid.UUID(body["document_id"])

    # Verify Document and DocumentACL in database
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            doc = (
                await session.execute(select(Document).where(Document.id == doc_id))
            ).scalar_one()
            assert doc.title == "Company Policy"
            assert doc.version == 1

            acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(DocumentACL.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(acls) == 1
            assert acls[0].principal_type == PrincipalType.tenant
            assert acls[0].user_id is None
            assert acls[0].group_id is None


# ==============================================================================
# 2. Restricted Upload (Users & Groups)
# ==============================================================================


@pytest.mark.asyncio
async def test_restricted_upload_with_valid_users_and_groups_succeeds(
    async_client: AsyncClient,
):
    """POST /v1/documents with restricted ACL creates Document and matching user/group ACL rows."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"RestrTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@r.com", role="tenant_admin"
            )
            emp1 = User(tenant_id=t_id, email=f"emp1_{suffix}@r.com", role="employee")
            group1 = Group(tenant_id=t_id, name=f"Finance_{suffix}")
            session.add_all([admin, emp1, group1])
            await session.flush()
            admin_id, emp1_id, group1_id = admin.id, emp1.id, group1.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    content = b"# Confidential Finance\n\nRestricted access only."
    files = {"file": ("finance.md", io.BytesIO(content), "text/markdown")}
    acl_payload = json.dumps(
        {
            "tenant_wide": False,
            "user_ids": [str(emp1_id)],
            "group_ids": [str(group1_id)],
        }
    )
    data = {"acl": acl_payload, "title": "Q3 Financials"}

    res = await async_client.post(
        "/v1/documents", headers=headers, files=files, data=data
    )
    assert res.status_code == 202
    doc_id = uuid.UUID(res.json()["document_id"])

    # Verify ACL rows in database
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(DocumentACL.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(acls) == 2
            principals = {(a.principal_type, a.user_id, a.group_id) for a in acls}
            assert (PrincipalType.user, emp1_id, None) in principals
            assert (PrincipalType.group, None, group1_id) in principals


# ==============================================================================
# 3. Missing ACL Returns 422
# ==============================================================================


@pytest.mark.asyncio
async def test_missing_acl_returns_422(async_client: AsyncClient):
    """POST /v1/documents without acl field must return HTTP 422."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"NoAcl_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@noacl.com", role="tenant_admin"
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    files = {"file": ("test.md", io.BytesIO(b"# Test"), "text/markdown")}

    # Send without acl field
    res = await async_client.post("/v1/documents", headers=headers, files=files)
    assert res.status_code == 422


# ==============================================================================
# 4. Invalid ACL Specification Returns 422
# ==============================================================================


@pytest.mark.asyncio
async def test_invalid_acl_returns_422(async_client: AsyncClient):
    """Malformed JSON, contradictory flags, or empty restricted ACLs return HTTP 422."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"InvAcl_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@inv.com", role="tenant_admin"
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # 1. Malformed JSON
    res1 = await async_client.post(
        "/v1/documents",
        headers=headers,
        files={"file": ("doc.md", io.BytesIO(b"# Doc"), "text/markdown")},
        data={"acl": "{not-valid-json"},
    )
    assert res1.status_code == 422

    # 2. Contradictory: tenant_wide=True with user_ids
    res2 = await async_client.post(
        "/v1/documents",
        headers=headers,
        files={"file": ("doc.md", io.BytesIO(b"# Doc"), "text/markdown")},
        data={
            "acl": json.dumps({"tenant_wide": True, "user_ids": [str(uuid.uuid4())]})
        },
    )
    assert res2.status_code == 422

    # 3. Restricted ACL with empty user and group lists
    res3 = await async_client.post(
        "/v1/documents",
        headers=headers,
        files={"file": ("doc.md", io.BytesIO(b"# Doc"), "text/markdown")},
        data={
            "acl": json.dumps({"tenant_wide": False, "user_ids": [], "group_ids": []})
        },
    )
    assert res3.status_code == 422


# ==============================================================================
# 5. Foreign / Nonexistent Principals Produce Same Generic Error (No Leakage)
# ==============================================================================


@pytest.mark.asyncio
async def test_foreign_or_nonexistent_principals_produce_same_generic_error(
    async_client: AsyncClient,
):
    """Foreign-tenant and completely nonexistent user IDs must produce identical 422 responses."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"LeakTenA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"LeakTenB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

            await set_tenant_context(session, t_a_id)
            admin_a = User(
                tenant_id=t_a_id, email=f"admin_{suffix}@a.com", role="tenant_admin"
            )
            session.add(admin_a)

            await set_tenant_context(session, t_b_id)
            user_b = User(
                tenant_id=t_b_id, email=f"user_{suffix}@b.com", role="employee"
            )
            session.add(user_b)
            await session.flush()
            admin_a_id, user_b_id = admin_a.id, user_b.id

    headers_a = make_headers(admin_a_id, t_a_id, "tenant_admin")
    non_existent_uuid = uuid.uuid4()

    # 1. Attempt upload with non-existent user ID
    res_nonexistent = await async_client.post(
        "/v1/documents",
        headers=headers_a,
        files={"file": ("doc.md", io.BytesIO(b"# Data"), "text/markdown")},
        data={
            "acl": json.dumps(
                {"tenant_wide": False, "user_ids": [str(non_existent_uuid)]}
            )
        },
    )
    assert res_nonexistent.status_code == 422
    err_nonexistent = res_nonexistent.json()

    # 2. Attempt upload with user ID belonging to Tenant B (foreign principal)
    res_foreign = await async_client.post(
        "/v1/documents",
        headers=headers_a,
        files={"file": ("doc.md", io.BytesIO(b"# Data"), "text/markdown")},
        data={"acl": json.dumps({"tenant_wide": False, "user_ids": [str(user_b_id)]})},
    )
    assert res_foreign.status_code == 422
    err_foreign = res_foreign.json()

    # CRITICAL: Both errors must be identical to prevent cross-tenant enumeration
    assert res_nonexistent.status_code == res_foreign.status_code == 422
    assert err_nonexistent.get("detail") == err_foreign.get("detail")
    if "error" in err_nonexistent and "error" in err_foreign:
        assert err_nonexistent["error"]["code"] == err_foreign["error"]["code"]
        assert err_nonexistent["error"]["message"] == err_foreign["error"]["message"]
    assert "one or more principals do not exist" in (
        err_foreign.get("detail") or err_foreign.get("error", {}).get("message", "")
    )


# ==============================================================================
# 6. Cross-Tenant Document Access Does Not Leak Existence
# ==============================================================================


@pytest.mark.asyncio
async def test_cross_tenant_document_access_does_not_leak_existence(
    async_client: AsyncClient,
):
    """GET /v1/documents/{id} for foreign document returns identical 404 to nonexistent document."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"IsoDocA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"IsoDocB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

            await set_tenant_context(session, t_a_id)
            admin_a = User(
                tenant_id=t_a_id, email=f"admin_{suffix}@a.com", role="tenant_admin"
            )
            session.add(admin_a)

            await set_tenant_context(session, t_b_id)
            admin_b = User(
                tenant_id=t_b_id, email=f"admin_{suffix}@b.com", role="tenant_admin"
            )
            session.add(admin_b)
            await session.flush()
            admin_a_id, admin_b_id = admin_a.id, admin_b.id

    headers_a = make_headers(admin_a_id, t_a_id, "tenant_admin")
    headers_b = make_headers(admin_b_id, t_b_id, "tenant_admin")

    # Tenant A uploads a document
    res_upload = await async_client.post(
        "/v1/documents",
        headers=headers_a,
        files={"file": ("sec.md", io.BytesIO(b"# Secret"), "text/markdown")},
        data={"acl": json.dumps({"tenant_wide": True})},
    )
    assert res_upload.status_code == 202
    doc_a_id = res_upload.json()["document_id"]

    # Tenant B queries Tenant A's document ID
    res_foreign = await async_client.get(f"/v1/documents/{doc_a_id}", headers=headers_b)
    assert res_foreign.status_code == 404

    # Tenant B queries a random non-existent UUID
    random_id = str(uuid.uuid4())
    res_nonexistent = await async_client.get(
        f"/v1/documents/{random_id}", headers=headers_b
    )
    assert res_nonexistent.status_code == 404

    # Both must have identical 404 responses
    assert res_foreign.status_code == res_nonexistent.status_code == 404
    body_foreign = res_foreign.json()
    body_nonexistent = res_nonexistent.json()
    assert body_foreign.get("detail") == body_nonexistent.get("detail")
    if "error" in body_foreign and "error" in body_nonexistent:
        assert body_foreign["error"]["code"] == body_nonexistent["error"]["code"]
        assert body_foreign["error"]["message"] == body_nonexistent["error"]["message"]


# ==============================================================================
# 7. Employee / Non-Authorized Role Receives 403
# ==============================================================================


@pytest.mark.asyncio
async def test_employee_non_authorized_role_receives_403(async_client: AsyncClient):
    """Non-tenant-admin (role="employee") receives HTTP 403 on POST /v1/documents."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"RoleTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            emp = User(tenant_id=t_id, email=f"emp_{suffix}@role.com", role="employee")
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@role.com", role="tenant_admin"
            )
            session.add_all([emp, admin])
            await session.flush()
            emp_id, admin_id = emp.id, admin.id

    headers_emp = make_headers(emp_id, t_id, "employee")
    headers_admin = make_headers(admin_id, t_id, "tenant_admin")

    files = {"file": ("doc.md", io.BytesIO(b"# Role Test"), "text/markdown")}
    data = {"acl": json.dumps({"tenant_wide": True})}

    # 1. Employee attempt -> 403 Forbidden
    res_emp = await async_client.post(
        "/v1/documents", headers=headers_emp, files=files, data=data
    )
    assert res_emp.status_code == 403

    # 2. Admin attempt -> 202 Accepted
    res_admin = await async_client.post(
        "/v1/documents", headers=headers_admin, files=files, data=data
    )
    assert res_admin.status_code == 202


# ==============================================================================
# 8. Document + ACL Creation is Atomic on Failure
# ==============================================================================


@pytest.mark.asyncio
async def test_document_and_acl_creation_atomic_on_failure(async_client: AsyncClient):
    """If database flush or ACL insertion fails, no Document or DocumentACL rows are committed."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"AtomTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@atom.com", role="tenant_admin"
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    content = b"# Atomic Test Document"
    files = {"file": ("atomic.md", io.BytesIO(content), "text/markdown")}
    data = {"acl": json.dumps({"tenant_wide": True})}

    # Patch build_acl_rows to simulate failure during ACL row generation
    with patch(
        "app.api.v1.documents.build_acl_rows",
        side_effect=RuntimeError("Simulated ACL building crash"),
    ):
        with pytest.raises(RuntimeError):
            await async_client.post(
                "/v1/documents", headers=headers, files=files, data=data
            )

    # Verify database has zero documents or ACLs created
    async with AsyncSessionLocal() as session:
        async with session.begin():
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
            assert len(docs) == 0

            acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(DocumentACL.tenant_id == t_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(acls) == 0


# ==============================================================================
# 9. Storage and Queue Failure Handling
# ==============================================================================


@pytest.mark.asyncio
async def test_storage_failure_handling(async_client: AsyncClient):
    """Storage failure raises HTTP 500 and creates no Document or DocumentACL database rows."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"StorFail_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@stor.com", role="tenant_admin"
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    files = {"file": ("doc.md", io.BytesIO(b"# Storage Fail"), "text/markdown")}
    data = {"acl": json.dumps({"tenant_wide": True})}

    with patch(
        "app.api.v1.documents.storage_service.upload_file",
        side_effect=OSError("MinIO connection reset"),
    ):
        res = await async_client.post(
            "/v1/documents", headers=headers, files=files, data=data
        )
        assert res.status_code == 500
        assert "Failed to store uploaded document file" in res.json()["detail"]

    # Verify zero document records exist in database
    async with AsyncSessionLocal() as session:
        async with session.begin():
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
            assert len(docs) == 0


@pytest.mark.asyncio
async def test_queue_failure_handling(async_client: AsyncClient):
    """Queue failure marks Document and IngestionJob as failed without crashing the API."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"QFail_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@q.com", role="tenant_admin"
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_headers(admin_id, t_id, "tenant_admin")
    files = {"file": ("qfail.md", io.BytesIO(b"# Queue Fail"), "text/markdown")}
    data = {"acl": json.dumps({"tenant_wide": True})}

    with patch(
        "app.api.v1.documents.ingestion_queue.enqueue_job",
        side_effect=RuntimeError("Redis connection refused"),
    ):
        res = await async_client.post(
            "/v1/documents", headers=headers, files=files, data=data
        )
        assert res.status_code == 202
        body = res.json()
        assert body["status"] == "failed"
        doc_id = uuid.UUID(body["document_id"])
        job_id = uuid.UUID(body["job_id"])

    # Verify document and job are marked failed in database
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            doc = (
                await session.execute(select(Document).where(Document.id == doc_id))
            ).scalar_one()
            assert doc.status == DocumentStatus.failed

            job = (
                await session.execute(
                    select(IngestionJob).where(IngestionJob.id == job_id)
                )
            ).scalar_one()
            assert job.status == JobStatus.failed
            assert "Redis connection refused" in job.error
