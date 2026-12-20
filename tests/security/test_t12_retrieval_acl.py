"""tests/security/test_t12_retrieval_acl.py — Tests for T12 Retrieval-Time Document ACL Enforcement.

Verifies:
1. Tenant-wide document is retrievable by tenant users.
2. Authorized user-specific grant works.
3. Authorized group grant works.
4. Unauthorized user cannot retrieve restricted documents.
5. Removing group membership immediately removes access (zero stale cache).
6. Updating ACL immediately changes retrieval access.
7. Foreign-tenant chunks never appear.
8. Missing ACL fails closed (zero ACL rows -> 0 results).
9. Pre-filtering ensures unauthorized chunks do not consume top-k ranking slots.
10. Tenant admin cannot bypass document ACL for content retrieval (ADR-09 D4).
11. All alternate retrieval paths (vector, text, hybrid, direct chunk, document chunks) enforce identical ACL rules.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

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
    UserGroup,
)
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.main import app
from app.retrieval.service import (
    get_chunk_by_id,
    get_document_chunks,
    get_visible_documents,
    search_chunks,
    search_chunks_hybrid,
    search_chunks_text,
)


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


def make_dummy_vector(seed_val: float) -> list[float]:
    """Create normalized 384-dimensional vector."""
    vec = [0.0] * 384
    vec[0] = seed_val
    vec[1] = 1.0 - (seed_val * seed_val) ** 0.5
    return vec


# ==============================================================================
# 1. Tenant-Wide Document Is Retrievable by Any Tenant User
# ==============================================================================


@pytest.mark.asyncio
async def test_tenant_wide_document_retrievable_by_tenant_users(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.9)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"TWTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user1 = User(tenant_id=t_id, email=f"u1_{suffix}@test.com", role="employee")
            user2 = User(tenant_id=t_id, email=f"u2_{suffix}@test.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Tenant-Wide Employee Handbook",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user1, user2, doc])
            await session.flush()
            u1_id, u2_id, doc_id = user1.id, user2.id, doc.id

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Standard working hours and employee benefits policy.",
                embedding=vec,
                page=1,
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.tenant,
            )
            session.add_all([chunk, acl])

    # Direct service check for user 1 & user 2
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            res1 = await search_chunks(session, t_id, u1_id, query_vector=vec, top_k=5)
            assert len(res1) == 1
            assert res1[0].document_id == doc_id
            assert "Standard working hours" in res1[0].content

            res2 = await search_chunks(session, t_id, u2_id, query_vector=vec, top_k=5)
            assert len(res2) == 1
            assert res2[0].document_id == doc_id

    # HTTP API check for user 1
    headers1 = make_headers(u1_id, t_id, "employee")
    api_res = await async_client.post(
        "/v1/retrieval/search",
        headers=headers1,
        json={"query": "working hours policy", "top_k": 5, "mode": "vector"},
    )
    assert api_res.status_code == 200
    assert api_res.json()["total"] >= 1


# ==============================================================================
# 2. Authorized User-Specific Grant Works
# ==============================================================================


@pytest.mark.asyncio
async def test_authorized_user_specific_grant_works():
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.85)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"UserGrantTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user_authorized = User(
                tenant_id=t_id, email=f"auth_{suffix}@test.com", role="employee"
            )
            user_other = User(
                tenant_id=t_id, email=f"other_{suffix}@test.com", role="employee"
            )
            doc = Document(
                tenant_id=t_id,
                title="Confidential Personal Appraisal",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user_authorized, user_other, doc])
            await session.flush()
            auth_uid, other_uid, doc_id = (
                user_authorized.id,
                user_other.id,
                doc.id,
            )

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Performance rating: Exceeds Expectations in Q3.",
                embedding=vec,
                page=1,
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=auth_uid,
            )
            session.add_all([chunk, acl])

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            # Authorized user retrieves chunk
            res_auth = await search_chunks(
                session, t_id, auth_uid, query_vector=vec, top_k=5
            )
            assert len(res_auth) == 1
            assert res_auth[0].document_id == doc_id
            assert "Performance rating" in res_auth[0].content

            # Other user gets 0 results
            res_other = await search_chunks(
                session, t_id, other_uid, query_vector=vec, top_k=5
            )
            assert len(res_other) == 0


# ==============================================================================
# 3. Authorized Group Grant Works
# ==============================================================================


@pytest.mark.asyncio
async def test_authorized_group_grant_works():
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.8)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"GroupGrantTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user_in_group = User(
                tenant_id=t_id, email=f"in_{suffix}@test.com", role="employee"
            )
            user_out_group = User(
                tenant_id=t_id, email=f"out_{suffix}@test.com", role="employee"
            )
            grp = Group(tenant_id=t_id, name=f"claims_investigation_{suffix}")
            doc = Document(
                tenant_id=t_id,
                title="Fraud Investigation Procedures",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user_in_group, user_out_group, grp, doc])
            await session.flush()
            in_uid, out_uid, grp_id, doc_id = (
                user_in_group.id,
                user_out_group.id,
                grp.id,
                doc.id,
            )

            # Assign membership
            membership = UserGroup(tenant_id=t_id, user_id=in_uid, group_id=grp_id)
            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Special investigative units verify hospital invoices over $20,000.",
                embedding=vec,
                page=1,
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.group,
                group_id=grp_id,
            )
            session.add_all([membership, chunk, acl])

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            # Member of group retrieves the chunk
            res_in = await search_chunks(
                session, t_id, in_uid, query_vector=vec, top_k=5
            )
            assert len(res_in) == 1
            assert res_in[0].document_id == doc_id

            # Non-member gets 0 results
            res_out = await search_chunks(
                session, t_id, out_uid, query_vector=vec, top_k=5
            )
            assert len(res_out) == 0


# ==============================================================================
# 4. Removing Group Membership Immediately Removes Access
# ==============================================================================


@pytest.mark.asyncio
async def test_removing_group_membership_immediately_removes_access():
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.75)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"RevokeTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(
                tenant_id=t_id, email=f"revokable_{suffix}@test.com", role="employee"
            )
            grp = Group(tenant_id=t_id, name=f"finance_team_{suffix}")
            doc = Document(
                tenant_id=t_id,
                title="Q4 Financial Outlook",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user, grp, doc])
            await session.flush()
            u_id, g_id, doc_id = user.id, grp.id, doc.id

            membership = UserGroup(tenant_id=t_id, user_id=u_id, group_id=g_id)
            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Forecasted Q4 EBITDA growth is 14.5% year over year.",
                embedding=vec,
                page=1,
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.group,
                group_id=g_id,
            )
            session.add_all([membership, chunk, acl])

    # 1. User has access initially
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            res1 = await search_chunks(session, t_id, u_id, query_vector=vec)
            assert len(res1) == 1

    # 2. Revoke membership directly from user_groups
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            await session.execute(
                delete(UserGroup).where(
                    UserGroup.tenant_id == t_id,
                    UserGroup.user_id == u_id,
                    UserGroup.group_id == g_id,
                )
            )

    # 3. Next query immediately yields 0 results (no stale cache)
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            res2 = await search_chunks(session, t_id, u_id, query_vector=vec)
            assert len(res2) == 0


# ==============================================================================
# 5. Updating ACL Immediately Changes Retrieval Access
# ==============================================================================


@pytest.mark.asyncio
async def test_updating_acl_immediately_changes_retrieval_access(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.7)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"UpdateACLRet_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            user1 = User(tenant_id=t_id, email=f"u1_{suffix}@test.com", role="employee")
            user2 = User(tenant_id=t_id, email=f"u2_{suffix}@test.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Executive Transfer Agreement",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([admin, user1, user2, doc])
            await session.flush()
            admin_id, u1_id, u2_id, doc_id = admin.id, user1.id, user2.id, doc.id

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Agreement terms for executive relocation package.",
                embedding=vec,
                page=1,
            )
            # Initially restricted to user 1
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=u1_id,
            )
            session.add_all([chunk, acl])

    # user1 sees it, user2 does not
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            assert len(await search_chunks(session, t_id, u1_id, query_vector=vec)) == 1
            assert len(await search_chunks(session, t_id, u2_id, query_vector=vec)) == 0

    # Admin calls PUT /v1/documents/{id}/acl transferring grant to user 2
    admin_headers = make_headers(admin_id, t_id, "tenant_admin")
    update_res = await async_client.put(
        f"/v1/documents/{doc_id}/acl",
        headers=admin_headers,
        json={"tenant_wide": False, "user_ids": [str(u2_id)]},
    )
    assert update_res.status_code == 200

    # Immediately: user1 lost access (0), user2 gained access (1)
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            assert len(await search_chunks(session, t_id, u1_id, query_vector=vec)) == 0
            assert len(await search_chunks(session, t_id, u2_id, query_vector=vec)) == 1


# ==============================================================================
# 6. Foreign-Tenant Chunks Never Appear
# ==============================================================================


@pytest.mark.asyncio
async def test_foreign_tenant_chunks_never_appear():
    suffix = uuid.uuid4().hex[:8]
    identical_vec = make_dummy_vector(0.99)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"ForeignA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"ForeignB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

            await set_tenant_context(session, t_a_id)
            user_a = User(tenant_id=t_a_id, email=f"ua_{suffix}@a.com", role="employee")
            session.add(user_a)

            await set_tenant_context(session, t_b_id)
            user_b = User(tenant_id=t_b_id, email=f"ub_{suffix}@b.com", role="employee")
            doc_b = Document(
                tenant_id=t_b_id,
                title="Tenant B Secret Data",
                source_hash=f"hb_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user_b, doc_b])
            await session.flush()
            ua_id, doc_b_id = user_a.id, doc_b.id

            chunk_b = Chunk(
                tenant_id=t_b_id,
                document_id=doc_b_id,
                version=1,
                chunk_index=0,
                content="Tenant B confidential diagnostic code.",
                embedding=identical_vec,
                page=1,
            )
            acl_b = DocumentACL(
                tenant_id=t_b_id,
                document_id=doc_b_id,
                principal_type=PrincipalType.tenant,
            )
            session.add_all([chunk_b, acl_b])

    # User A queries in Tenant A
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_a_id)
            res = await search_chunks(
                session, t_a_id, ua_id, query_vector=identical_vec, top_k=10
            )
            assert len(res) == 0


# ==============================================================================
# 7. Missing ACL Fails Closed
# ==============================================================================


@pytest.mark.asyncio
async def test_missing_acl_fails_closed():
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.95)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"NoACLTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(tenant_id=t_id, email=f"u_{suffix}@test.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Unshared Doc With Zero ACL Rows",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user, doc])
            await session.flush()
            u_id, doc_id = user.id, doc.id

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Sensitive orphaned data without any document_acl rows.",
                embedding=vec,
                page=1,
            )
            # Intentionally DO NOT add any DocumentACL row
            session.add(chunk)

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            # Vector search must fail closed -> 0 results
            res_search = await search_chunks(
                session, t_id, u_id, query_vector=vec, top_k=5
            )
            assert len(res_search) == 0

            # Visible documents query must fail closed -> document not visible
            vis_docs = await get_visible_documents(session, t_id, u_id)
            assert doc_id not in [d.id for d in vis_docs]

            # Direct chunk fetch must fail closed -> None
            chunk_res = await get_chunk_by_id(session, t_id, u_id, chunk.id)
            assert chunk_res is None


# ==============================================================================
# 8. Pre-Filtering Ensures Unauthorized Chunks Do Not Consume Top-K Slots
# ==============================================================================


@pytest.mark.asyncio
async def test_unauthorized_chunks_do_not_consume_top_k_slots():
    """Verify that ACL filtering in SQL WHERE evaluates BEFORE limit so unauthorized chunks

    with higher similarity scores cannot starve authorized chunks out of top-k slots.
    """
    suffix = uuid.uuid4().hex[:8]
    query_vec = make_dummy_vector(1.0)
    # Unauthorized chunks have near-perfect similarity (0.99)
    unauthorized_vec = make_dummy_vector(0.99)
    # Authorized chunks have lower similarity (0.60)
    authorized_vec = make_dummy_vector(0.60)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"TopKTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user1 = User(tenant_id=t_id, email=f"u1_{suffix}@test.com", role="employee")
            user2 = User(tenant_id=t_id, email=f"u2_{suffix}@test.com", role="employee")
            doc_unauth = Document(
                tenant_id=t_id,
                title="Unauthorized High Score Document",
                source_hash=f"hu_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            doc_auth = Document(
                tenant_id=t_id,
                title="Authorized Lower Score Document",
                source_hash=f"ha_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user1, user2, doc_unauth, doc_auth])
            await session.flush()
            u1_id, u2_id, doc_u_id, doc_a_id = (
                user1.id,
                user2.id,
                doc_unauth.id,
                doc_auth.id,
            )

            # 3 chunks in unauthorized doc (only user2 has grant)
            for i in range(3):
                c = Chunk(
                    tenant_id=t_id,
                    document_id=doc_u_id,
                    version=1,
                    chunk_index=i,
                    content=f"Unauthorized chunk #{i} with 0.99 match",
                    embedding=unauthorized_vec,
                    page=1,
                )
                session.add(c)
            acl_u = DocumentACL(
                tenant_id=t_id,
                document_id=doc_u_id,
                principal_type=PrincipalType.user,
                user_id=u2_id,
            )

            # 2 chunks in authorized doc (user1 has grant)
            for i in range(2):
                c = Chunk(
                    tenant_id=t_id,
                    document_id=doc_a_id,
                    version=1,
                    chunk_index=i,
                    content=f"Authorized chunk #{i} with 0.60 match",
                    embedding=authorized_vec,
                    page=1,
                )
                session.add(c)
            acl_a = DocumentACL(
                tenant_id=t_id,
                document_id=doc_a_id,
                principal_type=PrincipalType.user,
                user_id=u1_id,
            )
            session.add_all([acl_u, acl_a])

    # User 1 searches with top_k = 2
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            results = await search_chunks(
                session, t_id, u1_id, query_vector=query_vec, top_k=2
            )
            # Must return exactly 2 chunks, and BOTH must belong to the authorized doc!
            assert len(results) == 2
            for r in results:
                assert r.document_id == doc_a_id
                assert "Authorized chunk" in r.content


# ==============================================================================
# 9. Tenant Admin Cannot Bypass ACL
# ==============================================================================


@pytest.mark.asyncio
async def test_tenant_admin_cannot_bypass_acl():
    """Verify that tenant administrators do NOT automatically bypass document ACL for

    content retrieval (ADR-09 D4 Content Privacy).
    """
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.88)

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"AdminNoBypass_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin = User(
                tenant_id=t_id, email=f"admin_{suffix}@test.com", role="tenant_admin"
            )
            emp = User(tenant_id=t_id, email=f"emp_{suffix}@test.com", role="employee")
            doc = Document(
                tenant_id=t_id,
                title="Confidential Whistleblower Allegations",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([admin, emp, doc])
            await session.flush()
            admin_id, emp_id, doc_id = admin.id, emp.id, doc.id

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content="Whistleblower report alleging accounting irregularities.",
                embedding=vec,
                page=1,
            )
            # Restricted strictly to employee
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=emp_id,
            )
            session.add_all([chunk, acl])

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            # Tenant admin searches -> must return 0 results!
            admin_results = await search_chunks(
                session, t_id, admin_id, query_vector=vec, top_k=5
            )
            assert len(admin_results) == 0

            # Employee searches -> receives 1 result
            emp_results = await search_chunks(
                session, t_id, emp_id, query_vector=vec, top_k=5
            )
            assert len(emp_results) == 1
            assert emp_results[0].document_id == doc_id


# ==============================================================================
# 10. All Alternate Retrieval Paths Enforce the Same ACL Rules
# ==============================================================================


@pytest.mark.asyncio
async def test_all_retrieval_paths_enforce_identical_rules(
    async_client: AsyncClient,
):
    suffix = uuid.uuid4().hex[:8]
    vec = make_dummy_vector(0.82)
    search_term = "cryptographic"

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"PathsTen_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user_auth = User(
                tenant_id=t_id, email=f"auth_{suffix}@test.com", role="employee"
            )
            user_unauth = User(
                tenant_id=t_id, email=f"unauth_{suffix}@test.com", role="employee"
            )
            doc = Document(
                tenant_id=t_id,
                title="Cryptographic Key Protocol",
                source_hash=f"h_{suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user_auth, user_unauth, doc])
            await session.flush()
            auth_id, unauth_id, doc_id = user_auth.id, user_unauth.id, doc.id

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc_id,
                version=1,
                chunk_index=0,
                content=f"Hardware cryptographic security modules protect root keys ({suffix}).",
                embedding=vec,
                page=1,
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=auth_id,
            )
            session.add_all([chunk, acl])
            await session.flush()
            chunk_id = chunk.id

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)

            # Path A: Full-text search
            assert (
                len(
                    await search_chunks_text(
                        session, t_id, auth_id, query_text=search_term
                    )
                )
                == 1
            )
            assert (
                len(
                    await search_chunks_text(
                        session, t_id, unauth_id, query_text=search_term
                    )
                )
                == 0
            )

            # Path B: Hybrid search
            assert (
                len(
                    await search_chunks_hybrid(
                        session,
                        t_id,
                        auth_id,
                        query_text=search_term,
                        query_vector=vec,
                    )
                )
                == 1
            )
            assert (
                len(
                    await search_chunks_hybrid(
                        session,
                        t_id,
                        unauth_id,
                        query_text=search_term,
                        query_vector=vec,
                    )
                )
                == 0
            )

            # Path C: Direct chunk fetch
            assert await get_chunk_by_id(session, t_id, auth_id, chunk_id) is not None
            assert await get_chunk_by_id(session, t_id, unauth_id, chunk_id) is None

            # Path D: Document chunks fetch
            assert len(await get_document_chunks(session, t_id, auth_id, doc_id)) == 1
            assert len(await get_document_chunks(session, t_id, unauth_id, doc_id)) == 0

            # Path E: Visible documents fetch
            vis_auth = await get_visible_documents(session, t_id, auth_id)
            assert doc_id in [d.id for d in vis_auth]
            vis_unauth = await get_visible_documents(session, t_id, unauth_id)
            assert doc_id not in [d.id for d in vis_unauth]

    # Path F: HTTP Endpoints
    headers_auth = make_headers(auth_id, t_id, "employee")
    headers_unauth = make_headers(unauth_id, t_id, "employee")

    # API text search
    res_text_auth = await async_client.post(
        "/v1/retrieval/search",
        headers=headers_auth,
        json={"query": search_term, "mode": "text"},
    )
    assert res_text_auth.status_code == 200
    assert res_text_auth.json()["total"] == 1

    res_text_unauth = await async_client.post(
        "/v1/retrieval/search",
        headers=headers_unauth,
        json={"query": search_term, "mode": "text"},
    )
    assert res_text_unauth.status_code == 200
    assert res_text_unauth.json()["total"] == 0

    # API direct chunk
    res_chunk_auth = await async_client.get(
        f"/v1/retrieval/chunks/{chunk_id}", headers=headers_auth
    )
    assert res_chunk_auth.status_code == 200

    res_chunk_unauth = await async_client.get(
        f"/v1/retrieval/chunks/{chunk_id}", headers=headers_unauth
    )
    assert res_chunk_unauth.status_code == 404
