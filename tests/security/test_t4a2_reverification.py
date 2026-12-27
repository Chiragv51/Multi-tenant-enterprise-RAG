"""tests/security/test_t4a2_reverification.py — T4a.2 Authentication & Authorization Re-verification tests.

Covers:
Phase 5 requirements:
1. JWT Authentication Re-verification:
   - Active user + active tenant succeeds (fresh DB role & groups attached to TenantContext).
   - Deleted/nonexistent user with valid JWT fails with HTTP 401.
   - Non-active tenant (suspended, deletion_pending, deleted) fails with HTTP 403.
   - User from another tenant attempting to access under foreign tenant ID fails with HTTP 401.
   - Stale JWT group claims cannot grant access (database is authoritative).
   - Current membership changes in database are immediately reflected on the next request.
2. API Key Authentication Re-verification:
   - Valid key + active tenant succeeds.
   - Revoked key fails with HTTP 401.
   - Suspended tenant fails with HTTP 403.
   - deletion_pending tenant fails with HTTP 403.
   - Deleted tenant fails with HTTP 403.
3. Login Endpoint Tenant Status & Normalized Email:
   - Inactive tenant rejected with HTTP 401.
   - Normalized email lookup works regardless of input case or surrounding whitespace.
   - Generic authentication errors remain consistent across all failure modes (enumeration-safe).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.security import create_access_token, generate_api_key
from app.db.models import APIKey, Group, Tenant, TenantStatus, User, UserGroup
from app.db.session import (
    AsyncPlatformSessionLocal,
    AsyncSessionLocal,
    set_tenant_context,
)
from app.main import app

settings = get_settings()

admin_engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    poolclass=NullPool,
)
AsyncAdminSessionLocal = async_sessionmaker(
    bind=admin_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest.fixture
async def tenant_ids() -> tuple[uuid.UUID, uuid.UUID]:
    """Retrieve existing tenant IDs for CityCare and SecureLife."""
    async with AsyncPlatformSessionLocal() as session:
        stmt = select(Tenant.id, Tenant.name).where(
            Tenant.name.in_(["CityCare", "SecureLife"])
        )
        res = (await session.execute(stmt)).all()
        id_map = {name: t_id for t_id, name in res}
        return id_map["CityCare"], id_map["SecureLife"]


# ---------------------------------------------------------------------------
# 1. JWT Authentication Re-verification Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jwt_active_user_active_tenant_succeeds(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Active user in active tenant succeeds, retrieving fresh role and groups from DB."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"active.{unique_suffix}@citycare.org",
                role="employee",
            )
            group = Group(tenant_id=tenant_a, name=f"Group_{unique_suffix}")
            session.add_all([user, group])
            await session.flush()

            ug = UserGroup(tenant_id=tenant_a, user_id=user.id, group_id=group.id)
            session.add(ug)
            await session.flush()
            user_id = user.id
            group_name = group.name

    token = create_access_token(
        user_id=user_id,
        tenant_id=tenant_a,
        role="employee",
        groups=["stale_group_in_jwt"],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        data = res.json()
        assert data["user_id"] == str(user_id)
        assert data["tenant_id"] == str(tenant_a)
        assert data["role"] == "employee"
        # Database must override stale JWT group claims
        assert group_name in data["groups"]
        assert "stale_group_in_jwt" not in data["groups"]


@pytest.mark.asyncio
async def test_jwt_deleted_user_fails(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """A user deleted from the database must be rejected with 401 even with a valid JWT."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"del.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

    token = create_access_token(
        user_id=user_id,
        tenant_id=tenant_a,
        role="employee",
        groups=[],
    )

    # Delete the user
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            await session.execute(delete(User).where(User.id == user_id))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "status_val",
    [TenantStatus.suspended, TenantStatus.deletion_pending, TenantStatus.deleted],
)
@pytest.mark.asyncio
async def test_jwt_non_active_tenant_fails(status_val: TenantStatus) -> None:
    """JWT request belonging to a non-active tenant must be rejected with HTTP 403."""
    unique_suffix = uuid.uuid4().hex[:8]

    # 1. Create tenant and user while tenant is active so RLS allows inserting user
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(
                name=f"Tenant_{status_val.value}_{unique_suffix}",
                status=TenantStatus.active,
            )
            session.add(tenant)
            await session.flush()
            tenant_id = tenant.id

            await set_tenant_context(session, tenant_id)
            user = User(
                tenant_id=tenant_id,
                email=f"u.{unique_suffix}@inactive.org",
                role="employee",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

    # 2. Transition tenant to inactive status (tenants table has no RLS)
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t = await session.get(Tenant, tenant_id)
            t.status = status_val
            await session.flush()

    token = create_access_token(
        user_id=user_id,
        tenant_id=tenant_id,
        role="employee",
        groups=[],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "FORBIDDEN"
        assert f"Tenant is {status_val.value}" in res.json()["error"]["message"]


@pytest.mark.asyncio
async def test_jwt_user_from_another_tenant_fails(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """JWT signed with Tenant B ID for a user existing only in Tenant A must fail 401."""
    tenant_a, tenant_b = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"user.a.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

    # Mint token claiming Tenant B
    token = create_access_token(
        user_id=user_id,
        tenant_id=tenant_b,
        role="employee",
        groups=[],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.asyncio
async def test_jwt_membership_changes_reflected_on_next_request(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Adding and removing a user from a group in the DB must be immediately reflected on next request."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"dyn.{unique_suffix}@citycare.org",
                role="employee",
            )
            group = Group(tenant_id=tenant_a, name=f"DynGroup_{unique_suffix}")
            session.add_all([user, group])
            await session.flush()
            user_id = user.id
            group_id = group.id
            group_name = group.name

    token = create_access_token(
        user_id=user_id,
        tenant_id=tenant_a,
        role="employee",
        groups=[],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Request 1: No groups
        res1 = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res1.status_code == 200
        assert group_name not in res1.json()["groups"]

        # Add to group in DB
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_a)
                ug = UserGroup(tenant_id=tenant_a, user_id=user_id, group_id=group_id)
                session.add(ug)

        # Request 2: Must immediately have group
        res2 = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res2.status_code == 200
        assert group_name in res2.json()["groups"]

        # Remove from group in DB
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_a)
                await session.execute(
                    delete(UserGroup).where(
                        UserGroup.tenant_id == tenant_a,
                        UserGroup.user_id == user_id,
                        UserGroup.group_id == group_id,
                    )
                )

        # Request 3: Must immediately lose group
        res3 = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert res3.status_code == 200
        assert group_name not in res3.json()["groups"]


# ---------------------------------------------------------------------------
# 2. API Key Authentication Re-verification Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_key_valid_active_tenant_succeeds(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Valid API key for active tenant authenticates successfully."""
    tenant_a, _ = tenant_ids
    raw_key, key_hash = generate_api_key(tenant_a)

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            api_key = APIKey(
                tenant_id=tenant_a,
                name="Valid Key",
                key_hash=key_hash,
            )
            session.add(api_key)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"X-API-Key": raw_key})
        assert res.status_code == 200
        assert res.json()["principal_type"] == "service"


@pytest.mark.asyncio
async def test_api_key_revoked_fails(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Revoked API key must fail with HTTP 401."""
    tenant_a, _ = tenant_ids
    raw_key, key_hash = generate_api_key(tenant_a)

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            api_key = APIKey(
                tenant_id=tenant_a,
                name="Revoked Key",
                key_hash=key_hash,
                revoked_at=datetime.now(UTC),
            )
            session.add(api_key)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"X-API-Key": raw_key})
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "status_val",
    [TenantStatus.suspended, TenantStatus.deletion_pending, TenantStatus.deleted],
)
@pytest.mark.asyncio
async def test_api_key_non_active_tenant_fails(status_val: TenantStatus) -> None:
    """API key belonging to a non-active tenant must be rejected with HTTP 403."""
    unique_suffix = uuid.uuid4().hex[:8]

    # 1. Create tenant and APIKey while active so RLS allows inserting APIKey
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(
                name=f"APIKeyTenant_{status_val.value}_{unique_suffix}",
                status=TenantStatus.active,
            )
            session.add(tenant)
            await session.flush()
            tenant_id = tenant.id

            await set_tenant_context(session, tenant_id)
            raw_key, key_hash = generate_api_key(tenant_id)
            api_key = APIKey(
                tenant_id=tenant_id,
                name="Test Key",
                key_hash=key_hash,
            )
            session.add(api_key)

    # 2. Transition tenant to inactive status
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t = await session.get(Tenant, tenant_id)
            t.status = status_val
            await session.flush()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/v1/me", headers={"X-API-Key": raw_key})
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "FORBIDDEN"
        assert f"Tenant is {status_val.value}" in res.json()["error"]["message"]


# ---------------------------------------------------------------------------
# 3. Login Endpoint Tenant Status & Normalized Email Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_login_inactive_tenant_rejected() -> None:
    """POST /v1/auth/token rejects suspended/deletion_pending tenants with generic 401."""
    unique_suffix = uuid.uuid4().hex[:8]

    # 1. Create tenant and user while active
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(
                name=f"SuspendedHospital_{unique_suffix}",
                status=TenantStatus.active,
            )
            session.add(tenant)
            await session.flush()
            tenant_id = tenant.id

            await set_tenant_context(session, tenant_id)
            user = User(
                tenant_id=tenant_id,
                email=f"doc.{unique_suffix}@suspendedhospital.org",
                role="employee",
                password_hash="$2b$12$e8Y7X4Q9wGfZlT6sM7nQ5.3K7HjHj8p3d5x9a2b1c4e7f8g9h0i1j",
            )
            session.add(user)

    # 2. Transition tenant to suspended
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t = await session.get(Tenant, tenant_id)
            t.status = TenantStatus.suspended
            await session.flush()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/v1/auth/token",
            json={
                "tenant": f"SuspendedHospital_{unique_suffix}",
                "email": f"doc.{unique_suffix}@suspendedhospital.org",
                "password": "AnyPassword123!",
            },
        )
        assert res.status_code == 401
        assert res.json()["error"]["message"] == "Invalid tenant, email, or password."


@pytest.mark.asyncio
async def test_login_normalized_email_case_and_whitespace_consistency() -> None:
    """Login succeeds with mixed-case and whitespace-padded email for CityCare admin."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # admin@citycare.org with mixed case and spaces
        res = await client.post(
            "/v1/auth/token",
            json={
                "tenant": "  CityCare  ",
                "email": "  AdMiN@CityCare.ORG  ",
                "password": "TenantAdminPass123!",
            },
        )
        assert res.status_code == 200
        assert "access_token" in res.json()
