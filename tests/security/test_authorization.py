"""tests/security/test_authorization.py — comprehensive authorization and lifecycle test suite (T4a).

Covers test specifications:
- B1: Parametrized auth matrix: role x endpoint x expected HTTP status (marked xfail strict, reason="T4b")
- B2: Role escalation tests: employee cannot create admin, tenant_admin cannot set platform_admin (marked xfail strict, reason="T4c")
- B3: Auth context re-verification against DB:
      - Deleted/deactivated user with valid JWT rejected with 401
      - Suspended or deletion_pending tenant rejected with 403
      - Removed user from group immediately loses group ACL access
      (marked xfail strict, reason="T4a.2")
- B6: Fail-closed document visibility query:
      - Document with NO document_acl row is invisible to standard member retrieval
      (marked xfail strict, reason="T12")
- B7: Last admin protection:
      - Attempt to demote/delete last tenant_admin rejected with 400
      - Concurrency test with asyncio.Barrier over 20+ iterations: exactly one demotion/deletion succeeds, one left as admin
      (marked xfail strict, reason="T4c")
- B10: Privilege boundary:
      - rag_app role CANNOT insert, update, or delete rows in tenants table directly
      (marked xfail strict, reason="T4b")
"""

import asyncio
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.models import (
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
from app.db.session import set_tenant_context
from app.main import app

settings = get_settings()

engine = create_async_engine(
    settings.APP_DATABASE_URL,
    echo=False,
    poolclass=NullPool,
)
SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

admin_engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    poolclass=NullPool,
)
AdminSessionLocal = async_sessionmaker(
    bind=admin_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def tenant_ids() -> tuple[uuid.UUID, uuid.UUID]:
    """Retrieve existing tenant IDs for CityCare and SecureLife."""
    async with SessionLocal() as session:
        stmt = select(Tenant.id, Tenant.name).where(
            Tenant.name.in_(["CityCare", "SecureLife"])
        )
        res = (await session.execute(stmt)).all()
        id_map = {name: t_id for t_id, name in res}
        return id_map["CityCare"], id_map["SecureLife"]


def make_auth_headers(
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    role: str = "employee",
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


# ---------------------------------------------------------------------------
# B1: Parametrized Auth Matrix (T4b)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role,endpoint,method,expected_status",
    [
        # Public / open
        ("anonymous", "/health", "GET", 200),
        (
            "anonymous",
            "/v1/auth/token",
            "POST",
            422,
        ),  # Without credentials (validation error)
        # Unauthenticated calls to protected routes
        ("anonymous", "/v1/documents", "GET", 401),
        ("anonymous", "/v1/users", "GET", 401),
        ("anonymous", "/v1/admin/tenants", "GET", 401),
        # Employee
        ("employee", "/v1/documents", "GET", 200),
        ("employee", "/v1/users", "GET", 403),
        ("employee", "/v1/admin/tenants", "GET", 403),
        # Tenant Admin
        ("tenant_admin", "/v1/documents", "GET", 200),
        ("tenant_admin", "/v1/users", "GET", 200),
        ("tenant_admin", "/v1/admin/tenants", "GET", 403),
        # Platform Admin
        ("platform_admin", "/v1/documents", "GET", 200),
        ("platform_admin", "/v1/users", "GET", 200),
        ("platform_admin", "/v1/admin/tenants", "GET", 200),
    ],
)
@pytest.mark.asyncio
async def test_b1_auth_matrix(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
    role: str,
    endpoint: str,
    method: str,
    expected_status: int,
) -> None:
    tenant_a, _ = tenant_ids
    headers = {}
    if role != "anonymous":
        unique_suffix = uuid.uuid4().hex[:8]
        async with SessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_a)
                user = User(
                    tenant_id=tenant_a,
                    email=f"matrix_{role}_{unique_suffix}@citycare.org",
                    role=role,
                )
                session.add(user)
                await session.flush()
                user_id = user.id

        headers = make_auth_headers(user_id, tenant_a, role=role)

    if method == "GET":
        resp = await async_client.get(endpoint, headers=headers)
    elif method == "POST":
        resp = await async_client.post(endpoint, json={}, headers=headers)
    else:
        raise ValueError(f"Unsupported method {method}")

    assert resp.status_code == expected_status


# ---------------------------------------------------------------------------
# B2: Role Escalation Tests (T4c)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b2_employee_cannot_create_admin(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            emp = User(
                tenant_id=tenant_a,
                email=f"b2_emp_{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(emp)
            await session.flush()
            emp_id = emp.id

    headers = make_auth_headers(emp_id, tenant_a, role="employee")
    resp = await async_client.post(
        "/v1/users",
        json={"email": "newadmin@citycare.org", "role": "tenant_admin"},
        headers=headers,
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_b2_tenant_admin_cannot_promote_to_platform_admin(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            tadmin = User(
                tenant_id=tenant_a,
                email=f"b2_admin_{unique_suffix}@citycare.org",
                role="tenant_admin",
            )
            session.add(tadmin)
            await session.flush()
            admin_id = tadmin.id

    headers = make_auth_headers(admin_id, tenant_a, role="tenant_admin")
    resp = await async_client.post(
        "/v1/users",
        json={"email": "platform@citycare.org", "role": "platform_admin"},
        headers=headers,
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# B3: Auth Context Re-Verification Against DB (T4a.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b3_deleted_user_valid_jwt_rejected_with_401(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    # Create user in tenant A
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"temp.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

    # Mint valid JWT
    headers = make_auth_headers(user_id, tenant_a, role="employee")

    # Delete user from DB
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            await session.execute(delete(User).where(User.id == user_id))

    # Request with valid JWT must fail 401 because user no longer exists
    resp = await async_client.get("/v1/documents", headers=headers)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_b3_suspended_tenant_rejected_with_403(
    async_client: AsyncClient,
) -> None:
    unique_suffix = uuid.uuid4().hex[:8]

    # Create suspended tenant
    async with AdminSessionLocal() as session:
        async with session.begin():
            suspended_tenant = Tenant(
                name=f"Suspended Tenant {unique_suffix}",
                status=TenantStatus.suspended,
            )
            session.add(suspended_tenant)
            await session.flush()
            tenant_id = suspended_tenant.id

            await set_tenant_context(session, tenant_id)
            user = User(
                tenant_id=tenant_id,
                email=f"user.{unique_suffix}@suspended.org",
                role="employee",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

    headers = make_auth_headers(user_id, tenant_id, role="employee")
    resp = await async_client.get("/v1/documents", headers=headers)
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_b3_revoked_group_immediately_loses_acl_access(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"grp.user.{unique_suffix}@citycare.org",
                role="employee",
            )
            group = Group(tenant_id=tenant_a, name=f"Group {unique_suffix}")
            doc = Document(
                tenant_id=tenant_a,
                title=f"Secret Doc {unique_suffix}",
                source_hash=f"h_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user, group, doc])
            await session.flush()

            ug = UserGroup(tenant_id=tenant_a, user_id=user.id, group_id=group.id)
            acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc.id,
                principal_type=PrincipalType.group,
                group_id=group.id,
            )
            session.add_all([ug, acl])
            await session.flush()
            user_id = user.id
            doc_id = doc.id
            group_id = group.id

    headers = make_auth_headers(user_id, tenant_a, role="employee")

    # Remove user from group
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            await session.execute(
                delete(UserGroup).where(
                    UserGroup.tenant_id == tenant_a,
                    UserGroup.user_id == user_id,
                    UserGroup.group_id == group_id,
                )
            )

    # Subsequent request for document must fail 404/403
    resp = await async_client.get(f"/v1/documents/{doc_id}", headers=headers)
    assert resp.status_code in (403, 404)


# ---------------------------------------------------------------------------
# B6: Fail-Closed Document Visibility (T12)
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="T12: Fail-closed document search/retrieval query with ACL filter is implemented in T12",
)
@pytest.mark.asyncio
async def test_b6_document_with_no_acl_is_invisible(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """A document with NO rows in document_acl must NOT appear in search or retrieval results."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            # Create document with ZERO ACL rows
            doc = Document(
                tenant_id=tenant_a,
                title=f"Unshared Doc {unique_suffix}",
                source_hash=f"unshared_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            user = User(
                tenant_id=tenant_a,
                email=f"reader.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add_all([doc, user])
            await session.flush()
            doc_id = doc.id
            user_id = user.id

    # Simulate retrieval query for this user according to ADR-03:
    # A document is only visible if there is an ACL entry matching:
    # - principal_type = 'tenant' OR
    # - (principal_type = 'user' AND user_id = :user_id) OR
    # - (principal_type = 'group' AND group_id IN (SELECT group_id FROM user_groups WHERE user_id = :user_id))
    # In T12, query_visible_documents(session, tenant_id, user_id) will be implemented.
    # Here we assert that calling the intended retrieval service returns empty for doc_id:
    from app.services.retrieval import get_visible_documents  # type: ignore  # implemented in T12

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            visible_docs = await get_visible_documents(session, tenant_a, user_id)
            visible_ids = [d.id for d in visible_docs]
            assert doc_id not in visible_ids


# ---------------------------------------------------------------------------
# B7: Last Admin Protection & Concurrency Test (T4c)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b7_cannot_delete_last_tenant_admin(
    async_client: AsyncClient,
) -> None:
    """Attempting to demote or delete the single remaining tenant_admin must fail with HTTP 400."""
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(
                name=f"SoleAdminTenant_{unique_suffix}",
                status=TenantStatus.active,
            )
            session.add(tenant)
            await session.flush()
            sole_tenant_id = tenant.id

            await set_tenant_context(session, sole_tenant_id)
            admin = User(
                tenant_id=sole_tenant_id,
                email=f"sole_admin.{unique_suffix}@sole.org",
                role="tenant_admin",
            )
            session.add(admin)
            await session.flush()
            admin_id = admin.id

    headers = make_auth_headers(admin_id, sole_tenant_id, role="tenant_admin")
    resp = await async_client.delete(f"/v1/users/{admin_id}", headers=headers)
    assert resp.status_code == 400
    assert "Cannot delete or demote the last tenant_admin" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_b7_concurrent_last_admin_demotion_leaves_exactly_one_admin(
    async_client: AsyncClient,
) -> None:
    """Run 20 concurrent demotion requests against 2 admins; exactly 1 must succeed, 1 left as admin."""
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(
                name=f"TwoAdminTenant_{unique_suffix}",
                status=TenantStatus.active,
            )
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            admin1 = User(
                tenant_id=t_id,
                email=f"admin1.{unique_suffix}@twoadmin.org",
                role="tenant_admin",
            )
            admin2 = User(
                tenant_id=t_id,
                email=f"admin2.{unique_suffix}@twoadmin.org",
                role="tenant_admin",
            )
            session.add_all([admin1, admin2])
            await session.flush()
            admin1_id = admin1.id
            admin2_id = admin2.id

    barrier = asyncio.Barrier(20)
    headers = make_auth_headers(admin1_id, t_id, role="tenant_admin")

    async def try_demote(user_id: uuid.UUID) -> int:
        await barrier.wait()
        resp = await async_client.patch(
            f"/v1/users/{user_id}",
            json={"role": "employee"},
            headers=headers,
        )
        return resp.status_code

    # Launch 20 concurrent tasks (10 demoting admin1, 10 demoting admin2)
    tasks = [try_demote(admin1_id) for _ in range(10)] + [
        try_demote(admin2_id) for _ in range(10)
    ]
    results = await asyncio.gather(*tasks)

    # In T4c, only 1 demotion succeeds (HTTP 200), and exactly 1 admin remains in DB
    successes = [r for r in results if r == 200]
    assert len(successes) == 1

    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            res = await session.execute(
                select(User).where(
                    User.tenant_id == t_id,
                    User.role == "tenant_admin",
                )
            )
            remaining_admins = res.scalars().all()
            assert len(remaining_admins) == 1


# ---------------------------------------------------------------------------
# B10: Privilege Boundary: rag_app cannot modify tenants (T4b)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b10_rag_app_cannot_modify_tenants_table() -> None:
    """The runtime database role (rag_app) must not have INSERT/UPDATE/DELETE grants on tenants."""
    unique_suffix = uuid.uuid4().hex[:8]

    # Attempt to insert directly into tenants table using SessionLocal (which connects as rag_app)
    with pytest.raises(DBAPIError) as exc_info:
        async with SessionLocal() as session:
            async with session.begin():
                await session.execute(
                    text(
                        f"INSERT INTO tenants (name) VALUES ('Illegal Tenant {unique_suffix}')"
                    )
                )

    assert "permission denied for table tenants" in str(exc_info.value).lower()
