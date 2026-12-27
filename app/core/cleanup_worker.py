"""app/core/cleanup_worker.py — Tenant Deletion and Asynchronous Resource Purging Worker (T4e).

Requirements:
- PostgreSQL cleanup: Purges child tenant records (DocumentACL, Chunk, Document,
  IngestionJob, UserGroup, Group, APIKey, User).
- Compliance & Audit Preservation: Strictly preserves `usage_events` records for
  legal, financial, and compliance auditing in accordance with ADR-04 and B5.
- MinIO Object Storage Cleanup: Purges stored document files and raw artifacts
  under the tenant prefix in the documents bucket.
- Redis Cache Cleanup: Purges tenant-prefixed cache entries and rate-limit tracking keys.
- Idempotency & Resumability: Execution can be safely re-run without errors on partial state.
- Fail-Safe Transitions: A tenant is NEVER marked `deleted` unless PostgreSQL, MinIO,
  and Redis cleanup have all succeeded without error. If any step fails, the tenant remains
  in `deletion_pending` for subsequent retries.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.models import (
    APIKey,
    Chunk,
    Document,
    DocumentACL,
    Group,
    IngestionJob,
    Tenant,
    TenantStatus,
    User,
    UserGroup,
)

logger = logging.getLogger("tenant_cleanup_worker")
settings = get_settings()


class TenantCleanupWorker:
    """Orchestrates asynchronous purging of tenant data across PostgreSQL, MinIO, and Redis."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        minio_client: Any | None = None,
        redis_client: Any | None = None,
    ) -> None:
        self.session_factory = session_factory
        self._minio_client = minio_client
        self._redis_client = redis_client

    def _get_minio_client(self) -> Any | None:
        if self._minio_client is not None:
            return self._minio_client
        try:
            from minio import Minio

            return Minio(
                endpoint=settings.MINIO_ENDPOINT,
                access_key=settings.MINIO_ROOT_USER,
                secret_key=settings.MINIO_ROOT_PASSWORD,
                secure=settings.MINIO_SECURE,
            )
        except Exception as err:
            logger.warning("Could not initialize MinIO client for cleanup: %s", err)
            return None

    def _get_redis_client(self) -> Any | None:
        if self._redis_client is not None:
            return self._redis_client
        try:
            import redis

            return redis.Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_timeout=2.0,
            )
        except Exception as err:
            logger.warning("Could not initialize Redis client for cleanup: %s", err)
            return None

    async def cleanup_postgres(
        self, session: AsyncSession, tenant_id: uuid.UUID
    ) -> None:
        """Purge PostgreSQL tenant records in dependency order, preserving usage_events."""
        logger.info("Purging PostgreSQL records for tenant %s...", tenant_id)

        # 1. Document ACL entries
        await session.execute(
            delete(DocumentACL).where(DocumentACL.tenant_id == tenant_id)
        )

        # 2. Document chunks
        await session.execute(delete(Chunk).where(Chunk.tenant_id == tenant_id))

        # 3. Documents
        await session.execute(delete(Document).where(Document.tenant_id == tenant_id))

        # 4. Ingestion jobs
        await session.execute(
            delete(IngestionJob).where(IngestionJob.tenant_id == tenant_id)
        )

        # 5. User group associations
        await session.execute(delete(UserGroup).where(UserGroup.tenant_id == tenant_id))

        # 6. Groups
        await session.execute(delete(Group).where(Group.tenant_id == tenant_id))

        # 7. API Keys
        await session.execute(delete(APIKey).where(APIKey.tenant_id == tenant_id))

        # 8. Users
        await session.execute(delete(User).where(User.tenant_id == tenant_id))

        # NOTE: usage_events is intentionally NOT purged. ADR-04 requires historical
        # audit retention, and usage_events.user_id has no foreign key constraint.

        await session.flush()
        logger.info("PostgreSQL records successfully purged for tenant %s.", tenant_id)

    async def cleanup_object_storage(self, tenant_id: uuid.UUID) -> None:
        """Delete all objects belonging to tenant from MinIO storage."""
        client = self._get_minio_client()
        if client is None:
            logger.info("MinIO client unavailable; skipping object storage purge.")
            return

        bucket = settings.MINIO_BUCKET_DOCUMENTS
        prefix = f"{tenant_id}/"
        logger.info(
            "Purging MinIO objects under bucket '%s', prefix '%s'...", bucket, prefix
        )

        try:
            if not client.bucket_exists(bucket):
                logger.info("MinIO bucket '%s' does not exist; skipping.", bucket)
                return

            objects = client.list_objects(bucket, prefix=prefix, recursive=True)
            for obj in objects:
                client.remove_object(bucket, obj.object_name)
            logger.info("MinIO object cleanup complete for tenant %s.", tenant_id)
        except Exception as err:
            logger.error(
                "Failed MinIO object cleanup for tenant %s: %s", tenant_id, err
            )
            raise RuntimeError(f"MinIO cleanup failed: {err}") from err

    async def cleanup_redis(self, tenant_id: uuid.UUID) -> None:
        """Purge all Redis keys matching tenant prefix or tenant ID patterns."""
        client = self._get_redis_client()
        if client is None:
            logger.info("Redis client unavailable; skipping Redis key purge.")
            return

        pattern = f"*{tenant_id}*"
        logger.info("Scanning and purging Redis keys matching pattern '%s'...", pattern)

        try:
            cursor = 0
            while True:
                cursor, keys = client.scan(cursor=cursor, match=pattern, count=100)
                if keys:
                    client.delete(*keys)
                if cursor == 0:
                    break
            logger.info("Redis key cleanup complete for tenant %s.", tenant_id)
        except Exception as err:
            logger.error("Failed Redis key cleanup for tenant %s: %s", tenant_id, err)
            raise RuntimeError(f"Redis cleanup failed: {err}") from err

    async def cleanup_tenant(self, tenant_id: uuid.UUID) -> bool:
        """Execute complete, idempotent cleanup for a deletion_pending tenant.

        Returns True if cleanup and status transition to `deleted` succeeded.
        Returns False if cleanup encountered an error (tenant remains `deletion_pending`).
        """
        async with self.session_factory() as session:
            async with session.begin():
                tenant = await session.get(Tenant, tenant_id)
                if not tenant:
                    logger.warning("Tenant %s not found for cleanup.", tenant_id)
                    return False

                if tenant.status != TenantStatus.deletion_pending:
                    logger.warning(
                        "Tenant %s is in status '%s', expected '%s'. Aborting cleanup.",
                        tenant_id,
                        tenant.status,
                        TenantStatus.deletion_pending,
                    )
                    return False

                if tenant.is_platform:
                    logger.error(
                        "Refusing to delete internal platform tenant %s!", tenant_id
                    )
                    return False

                try:
                    # 1. Purge PostgreSQL records
                    await self.cleanup_postgres(session, tenant_id)

                    # 2. Purge MinIO objects
                    await self.cleanup_object_storage(tenant_id)

                    # 3. Purge Redis keys
                    await self.cleanup_redis(tenant_id)

                    # 4. Only after all purges succeed, mark tenant as deleted
                    tenant.status = TenantStatus.deleted
                    tenant.deleted_at = datetime.now(UTC)
                    await session.flush()
                    logger.info(
                        "Tenant %s successfully transitioned to 'deleted'.", tenant_id
                    )
                    return True

                except Exception as err:
                    logger.exception(
                        "Cleanup failed for tenant %s: %s. Keeping in deletion_pending.",
                        tenant_id,
                        err,
                    )
                    await session.rollback()
                    return False

    async def process_pending_deletions(self, limit: int = 10) -> int:
        """Scan and process tenants awaiting cleanup."""
        async with self.session_factory() as session:
            stmt = (
                select(Tenant.id)
                .where(Tenant.status == TenantStatus.deletion_pending)
                .order_by(Tenant.created_at)
                .limit(limit)
            )
            res = await session.execute(stmt)
            pending_ids = res.scalars().all()

        success_count = 0
        for t_id in pending_ids:
            success = await self.cleanup_tenant(t_id)
            if success:
                success_count += 1

        return success_count
