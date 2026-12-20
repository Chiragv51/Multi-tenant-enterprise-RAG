"""tests/security/test_t11a_acl_schema.py — Tests for T11a ACL Schema, Exclusivity Trigger, and Uniqueness.

Covers:
1. Database-level mutual exclusivity trigger between tenant-wide and user/group ACL entries.
2. Concurrent transaction safety for ACL exclusivity using parent row locks.
3. Partial unique indexes preventing duplicate grants (duplicate tenant, user, or group).
4. AclSpec validation and build_acl_rows pure function.
5. Regression coverage proving T10 document version updates preserve existing document_acl rows.
"""

from __future__ import annotations

import asyncio
import io
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError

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
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.main import app
from app.schemas.acl import AclSpec, build_acl_rows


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
# 1. AclSpec & build_acl_rows Pure Logic Tests
# ==============================================================================


def test_aclspec_validation_tenant_wide_success():
    spec = AclSpec(tenant_wide=True)
    assert spec.tenant_wide is True
    assert spec.user_ids == []
    assert spec.group_ids == []


def test_aclspec_validation_restricted_success():
    u1 = uuid.uuid4()
    u2 = uuid.uuid4()
    g1 = uuid.uuid4()
    spec = AclSpec(tenant_wide=False, user_ids=[u1, u2, u1], group_ids=[g1])
    assert spec.tenant_wide is False
    # Verifies deduplication
    assert spec.user_ids == [u1, u2]
    assert spec.group_ids == [g1]


def test_aclspec_validation_rejects_coexistence():
    u1 = uuid.uuid4()
    with pytest.raises(ValidationError) as exc_info:
        AclSpec(tenant_wide=True, user_ids=[u1])
    assert "Tenant-wide ACL cannot coexist" in str(exc_info.value)

    g1 = uuid.uuid4()
    with pytest.raises(ValidationError) as exc_info:
        AclSpec(tenant_wide=True, group_ids=[g1])
    assert "Tenant-wide ACL cannot coexist" in str(exc_info.value)


def test_build_acl_rows_tenant_wide():
    t_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    spec = AclSpec(tenant_wide=True)

    rows = build_acl_rows(spec, tenant_id=t_id, document_id=doc_id)
    assert len(rows) == 1
    assert rows[0].tenant_id == t_id
    assert rows[0].document_id == doc_id
    assert rows[0].principal_type == PrincipalType.tenant
    assert rows[0].user_id is None
    assert rows[0].group_id is None


def test_build_acl_rows_restricted():
    t_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    u1 = uuid.uuid4()
    g1 = uuid.uuid4()
    spec = AclSpec(tenant_wide=False, user_ids=[u1], group_ids=[g1])

    rows = build_acl_rows(spec, tenant_id=t_id, document_id=doc_id)
    assert len(rows) == 2
    user_rows = [r for r in rows if r.principal_type == PrincipalType.user]
    group_rows = [r for r in rows if r.principal_type == PrincipalType.group]
    assert len(user_rows) == 1
    assert user_rows[0].user_id == u1
    assert len(group_rows) == 1
    assert group_rows[0].group_id == g1


# ==============================================================================
# 2. Database Mutual Exclusivity Trigger Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_trigger_rejects_user_acl_when_tenant_wide_exists():
    """Trigger must reject adding user/group ACL if document is already tenant-wide."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ExclTenA_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(tenant_id=t_id, email=f"u_{suffix}@excl.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Public Doc",
                source_hash=f"hash_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user, doc])
            await session.flush()
            u_id, doc_id = user.id, doc.id

            # 1. Insert tenant-wide entry
            acl_tenant = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.tenant,
            )
            session.add(acl_tenant)
            await session.flush()

            # 2. Attempt to add restricted user ACL -> Trigger must reject
            acl_user = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=u_id,
            )
            session.add(acl_user)
            with pytest.raises((IntegrityError, DBAPIError)) as exc_info:
                await session.flush()
            assert (
                "exclusivity" in str(exc_info.value).lower()
                or "cannot" in str(exc_info.value).lower()
            )


@pytest.mark.asyncio
async def test_trigger_rejects_tenant_wide_when_user_acl_exists():
    """Trigger must reject adding tenant-wide ACL if document already has restricted ACL entries."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ExclTenB_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(tenant_id=t_id, email=f"u_{suffix}@excl.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Confidential Doc",
                source_hash=f"hash_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user, doc])
            await session.flush()
            u_id, doc_id = user.id, doc.id

            # 1. Insert restricted user entry
            acl_user = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=u_id,
            )
            session.add(acl_user)
            await session.flush()

            # 2. Attempt to add tenant-wide ACL -> Trigger must reject
            acl_tenant = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.tenant,
            )
            session.add(acl_tenant)
            with pytest.raises((IntegrityError, DBAPIError)) as exc_info:
                await session.flush()
            assert (
                "exclusivity" in str(exc_info.value).lower()
                or "cannot" in str(exc_info.value).lower()
            )


# ==============================================================================
# 3. Partial Unique Indexes Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_partial_unique_index_prevents_duplicate_grants():
    """Partial unique indexes must prevent duplicate tenant, user, or group grants."""
    suffix = uuid.uuid4().hex[:8]

    # First commit tenant, users, groups, and documents so they persist across test transactions
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"UniqTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user1 = User(tenant_id=t_id, email=f"u1_{suffix}@uniq.com", role="employee")
            group1 = Group(tenant_id=t_id, name=f"Group_{suffix}")
            doc1 = Document(
                tenant_id=t_id,
                title="Doc 1",
                source_hash=f"h1_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            doc2 = Document(
                tenant_id=t_id,
                title="Doc 2",
                source_hash=f"h2_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user1, group1, doc1, doc2])
            await session.flush()
            u1_id, g1_id, d1_id, d2_id = user1.id, group1.id, doc1.id, doc2.id

    # 1. Duplicate tenant-wide grant on doc1 -> Rejected
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=d1_id,
                    principal_type=PrincipalType.tenant,
                )
            )
            await session.flush()

            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=d1_id,
                    principal_type=PrincipalType.tenant,
                )
            )
            with pytest.raises(IntegrityError):
                await session.flush()

    # 2. Duplicate user grant on doc2 -> Rejected
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=d2_id,
                    principal_type=PrincipalType.user,
                    user_id=u1_id,
                )
            )
            await session.flush()

            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=d2_id,
                    principal_type=PrincipalType.user,
                    user_id=u1_id,
                )
            )
            with pytest.raises(IntegrityError):
                await session.flush()

    # 3. Duplicate group grant on doc2 -> Rejected
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=d2_id,
                    principal_type=PrincipalType.group,
                    group_id=g1_id,
                )
            )
            await session.flush()

            session.add(
                DocumentACL(
                    tenant_id=t_id,
                    document_id=d2_id,
                    principal_type=PrincipalType.group,
                    group_id=g1_id,
                )
            )
            with pytest.raises(IntegrityError):
                await session.flush()


# ==============================================================================
# 4. Concurrent Exclusivity Safety Test
# ==============================================================================


@pytest.mark.asyncio
async def test_trigger_concurrency_safe_locking():
    """Verify concurrent transactions inserting tenant-wide and user ACL are serialized safely."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"ConcTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(tenant_id=t_id, email=f"u_{suffix}@conc.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Conc Doc",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user, doc])
            await session.flush()
            u_id, d_id = user.id, doc.id

    barrier = asyncio.Barrier(2)
    results = []

    async def worker_tenant():
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, t_id)
                await barrier.wait()
                try:
                    session.add(
                        DocumentACL(
                            tenant_id=t_id,
                            document_id=d_id,
                            principal_type=PrincipalType.tenant,
                        )
                    )
                    await session.flush()
                    results.append("tenant_success")
                except Exception as err:
                    results.append(f"tenant_failed: {err}")

    async def worker_user():
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, t_id)
                await barrier.wait()
                try:
                    session.add(
                        DocumentACL(
                            tenant_id=t_id,
                            document_id=d_id,
                            principal_type=PrincipalType.user,
                            user_id=u_id,
                        )
                    )
                    await session.flush()
                    results.append("user_success")
                except Exception as err:
                    results.append(f"user_failed: {err}")

    await asyncio.gather(worker_tenant(), worker_user())

    # Exactly one transaction must succeed and the other must fail with an exclusivity error
    assert (
        "tenant_success" in results and any("user_failed" in r for r in results)
    ) or (
        "user_success" in results and any("tenant_failed" in r for r in results)
    ), f"Unexpected concurrency result: {results}"


# ==============================================================================
# 5. T10 Document Version Update Preserves Existing ACLs
# ==============================================================================


@pytest.mark.asyncio
async def test_t10_document_version_update_preserves_acls(async_client: AsyncClient):
    """Regression test proving document version increments preserve existing document_acl rows."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"PreserveTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@p.com", role="tenant_admin"
            )
            emp1 = User(tenant_id=t_id, email=f"emp1_{suffix}@p.com", role="employee")
            group1 = Group(tenant_id=t_id, name=f"Group_{suffix}")
            session.add_all([admin, emp1, group1])
            await session.flush()

            admin_id, emp1_id, group1_id = admin.id, emp1.id, group1.id

    headers = make_headers(admin_id, t_id, "tenant_admin")

    # 1. Upload initial document version 1
    content_v1 = b"# Specification v1\n\nOriginal text content."
    res_v1 = await async_client.post(
        "/v1/documents/upload",
        headers=headers,
        files={"file": ("spec.md", io.BytesIO(content_v1), "text/markdown")},
    )
    assert res_v1.status_code == 202
    doc_id = uuid.UUID(res_v1.json()["document_id"])
    job1_id = uuid.UUID(res_v1.json()["job_id"])

    # Wait for background ingestion to complete v1
    for _ in range(40):
        j_res = await async_client.get(f"/v1/documents/jobs/{job1_id}", headers=headers)
        if j_res.status_code == 200 and j_res.json()["status"] in (
            "succeeded",
            "failed",
        ):
            break
        await asyncio.sleep(0.5)

    # 2. Add custom restricted ACL entries for emp1 and group1
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            # Remove default tenant-wide ACL so we can have restricted ACLs
            doc_acls = (
                (
                    await session.execute(
                        select(DocumentACL).where(DocumentACL.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            for a in doc_acls:
                await session.delete(a)
            await session.flush()

            # Add user and group ACL entries
            user_acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=emp1_id,
            )
            group_acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.group,
                group_id=group1_id,
            )
            session.add_all([user_acl, group_acl])

    # 3. Upload version 2 of the document
    content_v2 = b"# Specification v2\n\nUpdated text content for version 2."
    res_v2 = await async_client.post(
        f"/v1/documents/{doc_id}/update",
        headers=headers,
        files={"file": ("spec.md", io.BytesIO(content_v2), "text/markdown")},
    )
    assert res_v2.status_code == 202
    assert res_v2.json()["version"] == 2
    job2_id = uuid.UUID(res_v2.json()["job_id"])

    # Wait for background ingestion to complete v2
    for _ in range(40):
        j_res = await async_client.get(f"/v1/documents/jobs/{job2_id}", headers=headers)
        if j_res.status_code == 200 and j_res.json()["status"] in (
            "succeeded",
            "failed",
        ):
            break
        await asyncio.sleep(0.5)

    # 4. Verify Document is version 2 and chunks were bumped
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            doc_record = (
                await session.execute(select(Document).where(Document.id == doc_id))
            ).scalar_one()
            assert doc_record.version == 2

            v2_chunks = (
                (
                    await session.execute(
                        select(Chunk).where(
                            Chunk.document_id == doc_id, Chunk.version == 2
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(v2_chunks) >= 1

            # 5. CRITICAL ASSERTION: The user and group ACL entries are preserved intact!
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
            acl_principals = {(a.principal_type, a.user_id, a.group_id) for a in acls}
            assert (PrincipalType.user, emp1_id, None) in acl_principals
            assert (PrincipalType.group, None, group1_id) in acl_principals
