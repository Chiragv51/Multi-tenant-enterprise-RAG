"""app/retrieval/cache.py — Tenant-isolated Redis query cache (T16).

Security guarantees:
- Cache keys ALWAYS include tenant_id, user_id (principal scope), and tenant ACL/doc epoch.
- Tenant A can NEVER hit Tenant B's cached response.
- Users with different ACLs in the same tenant NEVER share cache entries.
- Document upload, update, delete, or ACL change bumps the tenant epoch in O(1),
  immediately invalidating all stale cached answers for that tenant.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from typing import Any

import redis.asyncio as aioredis

from app.core.config import get_settings

logger = logging.getLogger("retrieval.cache")
settings = get_settings()

CACHE_KEY_PREFIX = "rag:qcache:v1"
EPOCH_KEY_PREFIX = "rag:qcache:epoch"


class TenantQueryCache:
    """Async Redis query cache with strict tenant + principal + epoch isolation."""

    def __init__(
        self,
        redis_url: str | None = None,
        ttl_seconds: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        self._redis_url = redis_url or settings.REDIS_URL
        self._ttl = (
            ttl_seconds if ttl_seconds is not None else settings.QUERY_CACHE_TTL_SECONDS
        )
        self._enabled = enabled if enabled is not None else settings.QUERY_CACHE_ENABLED
        self._client: aioredis.Redis | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _get_client(self) -> aioredis.Redis | None:
        if not self._enabled:
            return None
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if self._client is None or (
            self._loop is not None and self._loop is not running_loop
        ):
            self._client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
            self._loop = running_loop
        return self._client

    @staticmethod
    def build_cache_key(
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        epoch: int,
        question: str,
        top_k: int,
        document_ids: list[uuid.UUID] | None = None,
        rerank: bool = True,
    ) -> str:
        """Construct deterministic, tenant- and user-scoped cache key."""
        normalized_q = " ".join(question.strip().lower().split())
        doc_scope = (
            ",".join(sorted(str(d) for d in document_ids)) if document_ids else "all"
        )
        payload = f"{normalized_q}|k={top_k}|docs={doc_scope}|rerank={rerank}"
        query_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
        return f"{CACHE_KEY_PREFIX}:{tenant_id}:{user_id}:e{epoch}:{query_hash}"

    async def get_tenant_epoch(self, tenant_id: uuid.UUID) -> int:
        client = self._get_client()
        if client is None:
            return 0
        try:
            val = await client.get(f"{EPOCH_KEY_PREFIX}:{tenant_id}")
            return int(val) if val is not None else 0
        except Exception as err:
            logger.debug("Redis epoch read skipped: %s", err)
            return 0

    async def invalidate_tenant(self, tenant_id: uuid.UUID) -> int | None:
        """Bump tenant cache epoch so all prior cached answers for this tenant become unreachable."""
        client = self._get_client()
        if client is None:
            return None
        try:
            return int(await client.incr(f"{EPOCH_KEY_PREFIX}:{tenant_id}"))
        except Exception as err:
            logger.warning(
                "Failed to invalidate cache for tenant %s: %s", tenant_id, err
            )
            return None

    async def get(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        question: str,
        top_k: int,
        document_ids: list[uuid.UUID] | None = None,
        rerank: bool = True,
    ) -> dict[str, Any] | None:
        client = self._get_client()
        if client is None:
            return None
        try:
            epoch = await self.get_tenant_epoch(tenant_id)
            key = self.build_cache_key(
                tenant_id=tenant_id,
                user_id=user_id,
                epoch=epoch,
                question=question,
                top_k=top_k,
                document_ids=document_ids,
                rerank=rerank,
            )
            raw = await client.get(key)
            if not raw:
                return None
            data = json.loads(raw)
            # Defense-in-depth: verify tenant_id inside payload matches requesting tenant
            if str(data.get("tenant_id")) != str(tenant_id):
                logger.error("Cache tenant mismatch detected; rejecting cached entry.")
                return None
            return data
        except Exception as err:
            logger.debug("Redis cache get bypassed: %s", err)
            return None

    async def set(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        question: str,
        top_k: int,
        payload: dict[str, Any],
        document_ids: list[uuid.UUID] | None = None,
        rerank: bool = True,
    ) -> None:
        client = self._get_client()
        if client is None:
            return
        try:
            epoch = await self.get_tenant_epoch(tenant_id)
            key = self.build_cache_key(
                tenant_id=tenant_id,
                user_id=user_id,
                epoch=epoch,
                question=question,
                top_k=top_k,
                document_ids=document_ids,
                rerank=rerank,
            )
            stored = {**payload, "tenant_id": str(tenant_id), "user_id": str(user_id)}
            await client.set(key, json.dumps(stored), ex=self._ttl)
        except Exception as err:
            logger.debug("Redis cache set bypassed: %s", err)


query_cache = TenantQueryCache()
