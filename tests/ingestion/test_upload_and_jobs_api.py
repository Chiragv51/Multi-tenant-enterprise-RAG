"""tests/ingestion/test_upload_and_jobs_api.py — API integration tests for upload and jobs (T6, T9).

Verifies:
- Document upload API (/v1/documents/upload): file validation, metadata, 202 response.
- Rejection of invalid extensions and empty files with 400.
- Content-hash (SHA-256) duplicate detection (T9): second identical upload returns 200 duplicate.
- Job status endpoint (/v1/documents/jobs/{job_id}) strictly isolated per tenant.
- Cross-tenant job access returns 404 (preventing information disclosure).
"""

from __future__ import annotations

import io
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import create_access_token
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.models import Tenant, TenantStatus, User
from app.db.session import set_tenant_context
from app.main import app


@pytest.fixture
async def async_client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def make_headers(
    user_id: uuid.UUID, tenant_id: uuid.UUID, role: str = "employee"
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


@pytest.mark.asyncio
async def test_upload_document_and_job_lifecycle(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]

    # 1. Provision two distinct tenants and users
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"UploadTenantA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"UploadTenantB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

            await set_tenant_context(session, t_a_id)
            user_a = User(
                tenant_id=t_a_id, email=f"user_a_{suffix}@a.com", role="employee"
            )
            session.add(user_a)

            await set_tenant_context(session, t_b_id)
            user_b = User(
                tenant_id=t_b_id, email=f"user_b_{suffix}@b.com", role="employee"
            )
            session.add(user_b)
            await session.flush()

            u_a_id, u_b_id = user_a.id, user_b.id

    headers_a = make_headers(u_a_id, t_a_id, "employee")
    headers_b = make_headers(u_b_id, t_b_id, "employee")

    # 2. Upload valid Markdown file as Tenant A
    md_content = b"# Architecture\n\nRow level security is enforced across all tables."
    files = {"file": ("architecture.md", io.BytesIO(md_content), "text/markdown")}
    data = {"title": "Architecture Guide"}

    upload_res = await async_client.post(
        "/v1/documents/upload",
        headers=headers_a,
        files=files,
        data=data,
    )
    assert upload_res.status_code == 202
    upload_body = upload_res.json()
    assert upload_body["title"] == "Architecture Guide"
    assert upload_body["version"] == 1
    assert "document_id" in upload_body
    assert "job_id" in upload_body
    doc_id = upload_body["document_id"]
    job_id = upload_body["job_id"]

    # 3. Query job status as Tenant A -> 200 OK
    job_res_a = await async_client.get(
        f"/v1/documents/jobs/{job_id}", headers=headers_a
    )
    assert job_res_a.status_code == 200
    job_body = job_res_a.json()
    assert job_body["id"] == job_id
    assert job_body["document_id"] == doc_id
    assert job_body["tenant_id"] == str(t_a_id)
    assert "status" in job_body
    assert "progress" in job_body

    # 4. Cross-tenant isolation: Tenant B requesting Tenant A's job -> 404 NOT FOUND
    job_res_b = await async_client.get(
        f"/v1/documents/jobs/{job_id}", headers=headers_b
    )
    assert job_res_b.status_code == 404

    # 5. T9 Duplicate detection: Uploading identical file again within Tenant A returns 200
    files_dup = {"file": ("architecture.md", io.BytesIO(md_content), "text/markdown")}
    dup_res = await async_client.post(
        "/v1/documents/upload",
        headers=headers_a,
        files=files_dup,
        data={"title": "Architecture Duplicate"},
    )
    assert dup_res.status_code == 200
    dup_body = dup_res.json()
    assert dup_body["document_id"] == doc_id
    assert "Duplicate" in dup_body["message"]


@pytest.mark.asyncio
async def test_upload_validations_and_rejections(async_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ValTenant_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(tenant_id=t_id, email=f"val_{suffix}@val.com", role="employee")
            session.add(user)
            await session.flush()
            u_id = user.id

    headers = make_headers(u_id, t_id, "employee")

    # 1. Reject unsupported file extension
    files_bad_ext = {
        "file": (
            "malicious.exe",
            io.BytesIO(b"MZ...binary"),
            "application/x-msdownload",
        )
    }
    res_bad_ext = await async_client.post(
        "/v1/documents/upload", headers=headers, files=files_bad_ext
    )
    assert res_bad_ext.status_code == 400
    assert "Unsupported file format" in res_bad_ext.json()["detail"]

    # 2. Reject empty file
    files_empty = {"file": ("empty.md", io.BytesIO(b""), "text/markdown")}
    res_empty = await async_client.post(
        "/v1/documents/upload", headers=headers, files=files_empty
    )
    assert res_empty.status_code == 400
    assert "empty" in res_empty.json()["detail"].lower()
