"""app/ingestion/worker.py — Background Ingestion Queue Worker Process (T11).

Consumes jobs from Redis queue:
- Moves jobs from `rag:jobs:ingestion` to `rag:jobs:processing` atomically via BRPOPLPUSH.
- On startup, recovers uncompleted in-flight jobs (`recover_stale_jobs`).
- Executes pipeline processing under strict tenant RLS context.
- Handles retries, crashes, and dead-lettering.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import uuid
from typing import Any

import redis
from sqlalchemy import select

from app.core.config import get_settings
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.models import IngestionJob, JobStatus
from app.ingestion.pipeline import IngestionPipeline, ingestion_pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("ingestion.worker")
settings = get_settings()

REDIS_QUEUE_KEY = "rag:jobs:ingestion"
REDIS_PROCESSING_KEY = "rag:jobs:processing"


class IngestionWorker:
    """Worker loop consuming ingestion jobs with crash recovery."""

    def __init__(
        self,
        pipeline: IngestionPipeline | None = None,
        redis_client: redis.Redis | None = None,
    ) -> None:
        self.pipeline = pipeline or ingestion_pipeline
        self._redis = redis_client or redis.Redis.from_url(
            settings.REDIS_URL, decode_responses=True
        )
        self.running = True

    def stop(self) -> None:
        logger.info("Worker stop requested")
        self.running = False

    def recover_stale_jobs(self) -> int:
        """Move jobs stuck in processing list back to the active ingestion queue."""
        recovered = 0
        try:
            # Requeue any items left in the processing queue from previous worker crash
            while True:
                item = self._redis.rpoplpush(REDIS_PROCESSING_KEY, REDIS_QUEUE_KEY)
                if not item:
                    break
                recovered += 1
                logger.info(
                    "Recovered in-flight job payload from processing queue: %s", item
                )
        except Exception as err:
            logger.warning("Error recovering stale jobs from Redis: %s", err)
        return recovered

    async def run(self, max_jobs: int | None = None, poll_timeout: int = 1) -> int:
        """Run worker loop processing jobs."""
        recovered = self.recover_stale_jobs()
        if recovered:
            logger.info("Recovered %d stale jobs on startup", recovered)

        jobs_processed = 0
        logger.info(
            "Ingestion worker started, waiting for jobs on '%s'...", REDIS_QUEUE_KEY
        )

        while self.running:
            if max_jobs is not None and jobs_processed >= max_jobs:
                logger.info("Reached max_jobs limit (%d); exiting loop", max_jobs)
                break

            try:
                # Atomically pop from ingestion queue and push to processing queue
                payload_str = self._redis.brpoplpush(
                    REDIS_QUEUE_KEY, REDIS_PROCESSING_KEY, timeout=poll_timeout
                )
            except Exception as err:
                logger.warning("Redis queue pop failed: %s", err)
                await asyncio.sleep(1)
                continue

            if not payload_str:
                # No job available within timeout
                await asyncio.sleep(0.1)
                continue

            logger.info("Processing job payload: %s", payload_str)
            try:
                payload = json.loads(payload_str)
                job_id = uuid.UUID(payload["job_id"])
                tenant_id = uuid.UUID(payload["tenant_id"])

                success = await self.pipeline.process_job(
                    job_id=job_id,
                    tenant_id=tenant_id,
                )

                # Remove from processing list once execution completes (success or dead-letter)
                self._redis.lrem(REDIS_PROCESSING_KEY, 1, payload_str)
                if not success and max_jobs is None:
                    async with AsyncAdminSessionLocal() as session:
                        status_val = (
                            await session.execute(
                                select(IngestionJob.status).where(
                                    IngestionJob.id == job_id
                                )
                            )
                        ).scalar_one_or_none()
                    if status_val == JobStatus.retrying:
                        self._redis.rpush(REDIS_QUEUE_KEY, payload_str)
                        logger.info("Re-queued retrying job %s", job_id)
                jobs_processed += 1
                logger.info("Job %s finished with status: success=%s", job_id, success)

            except Exception as err:
                logger.error(
                    "Unhandled error processing payload %s: %s",
                    payload_str,
                    err,
                    exc_info=True,
                )
                # Remove if completely unparseable
                self._redis.lrem(REDIS_PROCESSING_KEY, 1, payload_str)

        logger.info(
            "Ingestion worker stopped. Total jobs processed: %d", jobs_processed
        )
        return jobs_processed


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-Tenant RAG Ingestion Worker")
    parser.add_argument(
        "--max-jobs", type=int, default=None, help="Exit after processing N jobs"
    )
    parser.add_argument(
        "--poll-timeout", type=int, default=1, help="Redis poll timeout in seconds"
    )
    args = parser.parse_args()

    worker = IngestionWorker()

    def handle_signal(sig: int, frame: Any) -> None:
        logger.info("Received signal %d, shutting down...", sig)
        worker.stop()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    asyncio.run(worker.run(max_jobs=args.max_jobs, poll_timeout=args.poll_timeout))


if __name__ == "__main__":
    main()
