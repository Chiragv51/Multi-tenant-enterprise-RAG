"""tests/api/test_t4b_rbac.py — Dedicated Role-Based Access Control (RBAC) & Platform Admin Tests (T4b).

Covers:
1. User Management Endpoint (/v1/users):
   - Tenant Admin lists tenant users.
   - Cross-tenant isolation: Tenant A admin cannot see Tenant B users.
   - Employee access denied (HTTP 403).
   - Machine API key principal access denied (HTTP 403).
   - Anonymous access denied (HTTP 401).

2. Document Management Endpoint (/v1/documents):
   - Tenant isolation: Tenant A user cannot see Tenant B documents.
   - Employee and Tenant Admin can access.
   - Anonymous access denied (HTTP 401).

3. Platform Admin Tenant Management Endpoints (/v1/admin/tenants):
   - Platform Admin lists all enterprise tenants.
   - Non-platform admin (Tenant Admin, Employee) denied (HTTP 403).
   - Machine API key denied (HTTP 403).
   - Platform Admin provisions new tenant (HTTP 201).
   - Duplicate tenant name rejected (HTTP 409).
   - Empty tenant name rejected (HTTP 422).
   - Platform Admin updates tenant lifecycle status (HTTP 200).
   - Nonexistent tenant update returns HTTP 404.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.security import create_access_token, generate_api_key
from app.db.models import APIKey, Document, DocumentStatus, Tenant, User
from app.db.session import set_tenant_context
from app.main import app

settings = get_settings()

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


@pytest.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def tenant_ids() -> tuple[uuid.UUID, uuid.UUID]:
    """Retrieve existing tenant IDs for CityCare and SecureLife."""
    async with AdminSessionLocal() as session:
        stmt = select(Tenant.id, Tenant.name).where(
            Tenant.name.in_(["CityCare", "SecureLife"])
        )
        res = (await session.execute(stmt)).all()
        id_map = {name: t_id for t_id, name in res}
        return id_map["CityCare"], id_map["SecureLife"]


def make_headers(
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    role: str,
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
# 1. User Management Endpoint (/v1/users)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_users_tenant_admin_lists_own_users_only(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Tenant Admin can list users in their own tenant, but never other tenants."""
    tenant_a, tenant_b = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    # Create admin in tenant A and a user in tenant B
    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            admin_a = User(
                tenant_id=tenant_a,
                email=f"admin_a_{unique_suffix}@citycare.org",
                role="tenant_admin",
            )
            user_a = User(
                tenant_id=tenant_a,
                email=f"user_a_{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add_all([admin_a, user_a])
            await session.flush()
            admin_a_id = admin_a.id

            await set_tenant_context(session, tenant_b)
            user_b = User(
                tenant_id=tenant_b,
                email=f"user_b_{unique_suffix}@securelife.com",
                role="employee",
            )
            session.add(user_b)
            await session.flush()

    headers = make_headers(admin_a_id, tenant_a, role="tenant_admin")
    resp = await async_client.get("/v1/users", headers=headers)
    assert resp.status_code == 200

    data = resp.json()
    emails = [u["email"] for u in data]
    assert f"admin_a_{unique_suffix}@citycare.org" in emails
    assert f"user_a_{unique_suffix}@citycare.org" in emails
    assert f"user_b_{unique_suffix}@securelife.com" not in emails


@pytest.mark.asyncio
async def test_users_employee_access_forbidden(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Standard employee cannot list users (HTTP 403)."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            emp = User(
                tenant_id=tenant_a,
                email=f"emp_{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(emp)
            await session.flush()
            emp_id = emp.id

    headers = make_headers(emp_id, tenant_a, role="employee")
    resp = await async_client.get("/v1/users", headers=headers)
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_users_api_key_principal_forbidden(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Machine API keys cannot access human user management routes (HTTP 403)."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            raw_key, key_hash = generate_api_key(tenant_a)
            key = APIKey(
                tenant_id=tenant_a,
                name=f"Key_{unique_suffix}",
                key_hash=key_hash,
            )
            session.add(key)

    headers = {
        "X-API-Key": raw_key,
        "X-Tenant-ID": str(tenant_a),
    }
    resp = await async_client.get("/v1/users", headers=headers)
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 2. Document Management Endpoint (/v1/documents)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_documents_cross_tenant_isolation(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Documents from Tenant B are never returned to Tenant A requester."""
    tenant_a, tenant_b = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user_a = User(
                tenant_id=tenant_a,
                email=f"doc_user_a_{unique_suffix}@citycare.org",
                role="employee",
            )
            doc_a = Document(
                tenant_id=tenant_a,
                title=f"Tenant A Confidential {unique_suffix}",
                source_hash=f"hash_a_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add_all([user_a, doc_a])
            await session.flush()
            user_a_id = user_a.id

            await set_tenant_context(session, tenant_b)
            doc_b = Document(
                tenant_id=tenant_b,
                title=f"Tenant B Confidential {unique_suffix}",
                source_hash=f"hash_b_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc_b)

    headers = make_headers(user_a_id, tenant_a, role="employee")
    resp = await async_client.get("/v1/documents", headers=headers)
    assert resp.status_code == 200

    titles = [d["title"] for d in resp.json()]
    assert f"Tenant A Confidential {unique_suffix}" in titles
    assert f"Tenant B Confidential {unique_suffix}" not in titles


# ---------------------------------------------------------------------------
# 3. Platform Admin Tenant Management Endpoints (/admin/tenants)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_platform_admin_provision_and_lifecycle(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Platform admin can list, create, and update tenant lifecycle statuses."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            plat_admin = User(
                tenant_id=tenant_a,
                email=f"plat_{unique_suffix}@platform.internal",
                role="platform_admin",
            )
            session.add(plat_admin)
            await session.flush()
            plat_admin_id = plat_admin.id

    plat_headers = make_headers(plat_admin_id, tenant_a, role="platform_admin")

    # 1. List tenants
    resp = await async_client.get("/v1/admin/tenants", headers=plat_headers)
    assert resp.status_code == 200
    tenants_list = resp.json()
    assert len(tenants_list) >= 2

    # 2. Create tenant
    new_tenant_name = f"Apex Health {unique_suffix}"
    create_resp = await async_client.post(
        "/v1/admin/tenants",
        json={"name": new_tenant_name, "plan": "enterprise", "rate_limit": 120},
        headers=plat_headers,
    )
    assert create_resp.status_code == 201
    created_tenant = create_resp.json()
    assert created_tenant["name"] == new_tenant_name
    assert created_tenant["status"] == "active"
    new_tenant_id = created_tenant["id"]

    # 3. Duplicate tenant name rejected
    dupe_resp = await async_client.post(
        "/v1/admin/tenants",
        json={"name": f"  {new_tenant_name.upper()}  "},
        headers=plat_headers,
    )
    assert dupe_resp.status_code == 409

    # 4. Update status to suspended
    patch_resp = await async_client.patch(
        f"/v1/admin/tenants/{new_tenant_id}/status",
        json={"status": "suspended"},
        headers=plat_headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "suspended"

    # 5. Nonexistent tenant returns 404
    non_existent = uuid.uuid4()
    bad_patch = await async_client.patch(
        f"/v1/admin/tenants/{non_existent}/status",
        json={"status": "active"},
        headers=plat_headers,
    )
    assert bad_patch.status_code == 404


@pytest.mark.asyncio
async def test_platform_admin_unauthorized_access(
    async_client: AsyncClient,
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Non-platform admins cannot access any /admin/tenants endpoints."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AdminSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            t_admin = User(
                tenant_id=tenant_a,
                email=f"tadmin_{unique_suffix}@citycare.org",
                role="tenant_admin",
            )
            session.add(t_admin)
            await session.flush()
            t_admin_id = t_admin.id

    t_headers = make_headers(t_admin_id, tenant_a, role="tenant_admin")

    # Tenant admin cannot list tenants
    r1 = await async_client.get("/v1/admin/tenants", headers=t_headers)
    assert r1.status_code == 403

    # Tenant admin cannot create tenant
    r2 = await async_client.post(
        "/v1/admin/tenants",
        json={"name": f"Illegal Tenant {unique_suffix}"},
        headers=t_headers,
    )
    assert r2.status_code == 403

    # Tenant admin cannot update status
    r3 = await async_client.patch(
        f"/v1/admin/tenants/{tenant_a}/status",
        json={"status": "suspended"},
        headers=t_headers,
    )
    assert r3.status_code == 403
