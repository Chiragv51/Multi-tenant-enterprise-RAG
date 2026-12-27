"""app/ingestion/queue.py — Asynchronous Job Queue and Worker (T6, T9).

Provides job enqueuing and processing:
- Uses Redis list (`RPUSH` / `BLPOP`) when Redis is available.
- Backed by asynchronous background task execution for non-blocking API responses.
- Supports direct execution (`worker.process_job`) for deterministic test verification.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any

from app.core.config import get_settings
from app.ingestion.pipeline import IngestionPipeline, ingestion_pipeline

logger = logging.getLogger("ingestion.queue")
settings = get_settings()

REDIS_QUEUE_KEY = "rag:jobs:ingestion"


class IngestionQueue:
    """Manages ingestion job queuing and asynchronous dispatch."""

    def __init__(
        self,
        pipeline: IngestionPipeline | None = None,
        redis_client: Any | None = None,
    ) -> None:
        self.pipeline = pipeline or ingestion_pipeline
        self._redis_client = redis_client
        self._active_tasks: set[asyncio.Task[Any]] = set()

    def _get_redis(self) -> Any | None:
        if self._redis_client is not None:
            return self._redis_client
        try:
            import redis

            client = redis.Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_timeout=2.0,
            )
            client.ping()
            self._redis_client = client
            return client
        except Exception as err:
            logger.debug(
                "Redis queue unavailable (%s). Falling back to direct async worker.",
                err,
            )
            return None

    def enqueue_job(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> None:
        """Enqueue an ingestion job for background processing."""
        payload = {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "document_id": str(document_id),
        }

        # 1. Push to Redis queue if connected
        redis = self._get_redis()
        if redis is not None:
            try:
                redis.rpush(REDIS_QUEUE_KEY, json.dumps(payload))
                logger.info("Enqueued job %s to Redis queue", job_id)
            except Exception as err:
                logger.warning("Failed to push job %s to Redis: %s", job_id, err)

        # 2. Dispatch background asyncio task if inline worker is enabled
        enable_inline = os.environ.get("ENABLE_INLINE_WORKER", "true").lower() not in (
            "0",
            "false",
            "no",
        )
        if enable_inline:
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(
                    self.pipeline.process_job(job_id=job_id, tenant_id=tenant_id)
                )
                self._active_tasks.add(task)
                task.add_done_callback(self._active_tasks.discard)
            except RuntimeError:
                # When outside an active event loop, task will be picked up by worker or test
                pass

    async def process_job(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
    ) -> bool:
        """Directly process a job (useful for deterministic tests and queue workers)."""
        return await self.pipeline.process_job(job_id=job_id, tenant_id=tenant_id)

    async def shutdown(self, timeout: float = 10.0) -> None:
        """Gracefully await in-flight inline ingestion tasks before DB pool teardown."""
        if not self._active_tasks:
            return
        pending = list(self._active_tasks)
        logger.info("Draining %d inline ingestion task(s) on shutdown", len(pending))
        done, still_pending = await asyncio.wait(pending, timeout=timeout)
        for task in still_pending:
            task.cancel()
        if still_pending:
            await asyncio.gather(*still_pending, return_exceptions=True)


# Global singleton instance
ingestion_queue = IngestionQueue()
