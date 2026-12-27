"""tests/api/test_t4e_cleanup.py — Tenant Lifecycle Cleanup Worker Tests (T4e).

Validates:
1. Complete, asynchronous, multi-store cleanup:
   - Purges PostgreSQL resources: DocumentACL, Chunk, Document, IngestionJob, UserGroup, Group, APIKey, User.
   - Preserves legal/financial compliance audit records (usage_events).
   - Purges MinIO object storage under tenant prefix.
   - Purges Redis keys matching tenant pattern.
   - Transitions tenant status from deletion_pending to deleted with deleted_at set.
2. Failure and rollback handling:
   - If storage or Redis purge fails, transaction rolls back.
   - Tenant remains in deletion_pending status.
3. Platform tenant protection:
   - Worker refuses to cleanup or delete is_platform=True tenant.
   - Platform admin API rejects status modification for is_platform=True tenant with HTTP 400.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.cleanup_worker import TenantCleanupWorker
from app.core.config import get_settings
from app.core.security import create_access_token, hash_api_key
from app.db.models import (
    APIKey,
    Chunk,
    Document,
    DocumentACL,
    DocumentStatus,
    Group,
    IngestionJob,
    JobStatus,
    PrincipalType,
    Tenant,
    TenantStatus,
    UsageEvent,
    User,
    UserGroup,
)
from app.db.session import set_tenant_context
from app.main import app

settings = get_settings()

test_engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    poolclass=NullPool,
)
TestSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_t4e_cleanup_worker_full_purge_preserves_usage_events():
    """Worker purges all child records, storage, and cache, but preserves usage_events."""
    unique_suffix = uuid.uuid4().hex[:8]

    # Mock MinIO and Redis clients
    mock_minio = MagicMock()
    mock_minio.bucket_exists.return_value = True
    fake_obj1 = MagicMock()
    fake_obj1.object_name = "dummy_obj_1"
    fake_obj2 = MagicMock()
    fake_obj2.object_name = "dummy_obj_2"
    mock_minio.list_objects.return_value = [fake_obj1, fake_obj2]

    mock_redis = MagicMock()
    mock_redis.scan.side_effect = [
        (42, ["cache:key1", "cache:key2"]),
        (0, ["cache:key3"]),
    ]

    async with TestSessionLocal() as session:
        async with session.begin():
            # 1. Create a tenant in deletion_pending
            tenant = Tenant(
                name=f"CleanupTenant_{unique_suffix}",
                status=TenantStatus.deletion_pending,
            )
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)

            # 2. Add User & Group & UserGroup
            user = User(
                tenant_id=t_id,
                email=f"user.{unique_suffix}@cleanuptest.org",
                role="employee",
            )
            group = Group(
                tenant_id=t_id,
                name=f"Group_{unique_suffix}",
            )
            session.add_all([user, group])
            await session.flush()

            ug = UserGroup(
                tenant_id=t_id,
                user_id=user.id,
                group_id=group.id,
            )
            session.add(ug)

            # 3. Add API Key
            api_key = APIKey(
                tenant_id=t_id,
                key_hash=hash_api_key(f"test_key_{unique_suffix}"),
                name="Cleanup API Key",
            )
            session.add(api_key)

            # 4. Add Document, Chunk, DocumentACL, IngestionJob
            doc = Document(
                tenant_id=t_id,
                title=f"Doc_{unique_suffix}",
                source_hash="a" * 64,
                status=DocumentStatus.indexed,
            )
            session.add(doc)
            await session.flush()

            chunk = Chunk(
                tenant_id=t_id,
                document_id=doc.id,
                version=doc.version,
                chunk_index=0,
                content="Sample chunk content for cleanup test.",
            )
            acl = DocumentACL(
                tenant_id=t_id,
                document_id=doc.id,
                principal_type=PrincipalType.user,
                user_id=user.id,
                group_id=None,
            )
            job = IngestionJob(
                tenant_id=t_id,
                document_id=doc.id,
                status=JobStatus.succeeded,
            )
            session.add_all([chunk, acl, job])

            # 5. Add Compliance UsageEvent (must be preserved!)
            usage = UsageEvent(
                tenant_id=t_id,
                user_id=user.id,
                query_tokens=10,
                answer_tokens=20,
                cost=0.005,
                latency_ms=120,
            )
            session.add(usage)
            await session.flush()
            usage_id = usage.id

    # Instantiate worker with mocks
    worker = TenantCleanupWorker(
        session_factory=TestSessionLocal,
        minio_client=mock_minio,
        redis_client=mock_redis,
    )

    # Execute cleanup
    success = await worker.cleanup_tenant(t_id)
    assert success is True

    # Verify MinIO & Redis mock interactions
    assert mock_minio.remove_object.call_count == 2
    assert mock_redis.delete.call_count == 2

    # Verify PostgreSQL database state
    async with TestSessionLocal() as session:
        async with session.begin():
            # Check tenant record
            tenant = await session.get(Tenant, t_id)
            assert tenant is not None
            assert tenant.status == TenantStatus.deleted
            assert tenant.deleted_at is not None

            # Check child records are purged
            users = (
                (await session.execute(select(User).where(User.tenant_id == t_id)))
                .scalars()
                .all()
            )
            assert len(users) == 0

            groups = (
                (await session.execute(select(Group).where(Group.tenant_id == t_id)))
                .scalars()
                .all()
            )
            assert len(groups) == 0

            user_groups = (
                (
                    await session.execute(
                        select(UserGroup).where(UserGroup.tenant_id == t_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(user_groups) == 0

            api_keys = (
                (await session.execute(select(APIKey).where(APIKey.tenant_id == t_id)))
                .scalars()
                .all()
            )
            assert len(api_keys) == 0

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

            chunks = (
                (await session.execute(select(Chunk).where(Chunk.tenant_id == t_id)))
                .scalars()
                .all()
            )
            assert len(chunks) == 0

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

            jobs = (
                (
                    await session.execute(
                        select(IngestionJob).where(IngestionJob.tenant_id == t_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(jobs) == 0

            # Check compliance audit record IS PRESERVED
            usage_records = (
                (
                    await session.execute(
                        select(UsageEvent).where(UsageEvent.id == usage_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(usage_records) == 1
            assert usage_records[0].tenant_id == t_id


@pytest.mark.asyncio
async def test_t4e_cleanup_worker_failure_rolls_back():
    """If object storage cleanup fails, DB rollback occurs and status remains deletion_pending."""
    unique_suffix = uuid.uuid4().hex[:8]

    # Mock MinIO to raise an exception
    mock_minio = MagicMock()
    mock_minio.bucket_exists.side_effect = RuntimeError("MinIO S3 connection timed out")

    async with TestSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(
                name=f"FailingCleanup_{unique_suffix}",
                status=TenantStatus.deletion_pending,
            )
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

            await set_tenant_context(session, t_id)
            user = User(
                tenant_id=t_id,
                email=f"failuser.{unique_suffix}@cleanuptest.org",
                role="employee",
            )
            session.add(user)
            await session.flush()

    worker = TenantCleanupWorker(
        session_factory=TestSessionLocal,
        minio_client=mock_minio,
    )

    success = await worker.cleanup_tenant(t_id)
    assert success is False

    # Verify tenant is STILL in deletion_pending and user was not deleted due to rollback
    async with TestSessionLocal() as session:
        async with session.begin():
            tenant = await session.get(Tenant, t_id)
            assert tenant is not None
            assert tenant.status == TenantStatus.deletion_pending
            assert tenant.deleted_at is None

            users = (
                (await session.execute(select(User).where(User.tenant_id == t_id)))
                .scalars()
                .all()
            )
            assert len(users) == 1


@pytest.mark.asyncio
async def test_t4e_protect_internal_platform_tenant(async_client: AsyncClient):
    """Platform tenant cannot be deleted by cleanup worker or modified via status API."""
    unique_suffix = uuid.uuid4().hex[:8]

    created_tenant = False
    async with TestSessionLocal() as session:
        async with session.begin():
            # Check if platform tenant already exists (enforced by uq_tenants_is_platform)
            stmt = select(Tenant).where(Tenant.is_platform.is_(True))
            platform_tenant = (await session.execute(stmt)).scalar_one_or_none()
            if not platform_tenant:
                platform_tenant = Tenant(
                    name=f"PlatformTenant_{unique_suffix}",
                    status=TenantStatus.active,
                    is_platform=True,
                )
                session.add(platform_tenant)
                await session.flush()
                created_tenant = True
            platform_tenant_id = platform_tenant.id

            await set_tenant_context(session, platform_tenant_id)
            admin_user = User(
                tenant_id=platform_tenant_id,
                email=f"sysadmin.{unique_suffix}@platform.internal",
                role="platform_admin",
            )
            session.add(admin_user)
            await session.flush()
            admin_id = admin_user.id

    try:
        worker = TenantCleanupWorker(session_factory=TestSessionLocal)
        # Direct cleanup call must refuse
        success = await worker.cleanup_tenant(platform_tenant_id)
        assert success is False

        # Platform Admin API PATCH /v1/admin/tenants/{id}/status must reject modification of platform tenant
        token = create_access_token(
            user_id=admin_id,
            tenant_id=platform_tenant_id,
            role="platform_admin",
            groups=[],
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Tenant-ID": str(platform_tenant_id),
        }

        # Attempt suspend
        resp = await async_client.patch(
            f"/v1/admin/tenants/{platform_tenant_id}/status",
            json={"status": "suspended"},
            headers=headers,
        )
        assert resp.status_code == 400
        assert "internal platform tenant" in resp.json()["detail"]

        # Attempt deletion_pending
        resp = await async_client.patch(
            f"/v1/admin/tenants/{platform_tenant_id}/status",
            json={"status": "deletion_pending"},
            headers=headers,
        )
        assert resp.status_code == 400
        assert "internal platform tenant" in resp.json()["detail"]

        # Verify platform tenant status is unchanged
        async with TestSessionLocal() as session:
            t = await session.get(Tenant, platform_tenant_id)
            assert t is not None
            assert t.status == TenantStatus.active
    finally:
        async with TestSessionLocal() as session:
            async with session.begin():
                u = await session.get(User, admin_id)
                if u:
                    await session.delete(u)
                if created_tenant:
                    t = await session.get(Tenant, platform_tenant_id)
                    if t:
                        await session.delete(t)
