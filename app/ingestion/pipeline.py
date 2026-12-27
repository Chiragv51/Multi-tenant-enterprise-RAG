"""app/ingestion/pipeline.py — Integrated Document Ingestion Pipeline (T6, T7, T8, T9, T10).

Orchestrates the complete ingestion lifecycle:
1. Retrieval: Download raw document bytes from tenant-scoped storage.
2. Parsing: Format-specific parsing (PDF, DOCX, Markdown, HTML) with structural metadata.
3. Chunking: Configurable, metadata-preserving, page-aware chunk generation.
4. Embedding: Batch 384-dim vector generation.
5. Vector Upsert: Atomic database insertion into pgvector `chunks` table under tenant RLS.
6. Cleanup: Obsolete chunk deletion on version bump (T10).
7. Error & Retry Handling: Bounded retries (max_attempts), error tracking, dead-letter state.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Chunk, Document, DocumentStatus, IngestionJob, JobStatus
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.ingestion.chunker import DocumentChunker
from app.ingestion.embeddings import EmbeddingService, embedding_service
from app.ingestion.parsers.base import ParserError
from app.ingestion.parsers.factory import get_parser
from app.ingestion.storage import StorageService, storage_service

logger = logging.getLogger("ingestion.pipeline")
MAX_ATTEMPTS = 3


class IngestionPipeline:
    """End-to-end document processing pipeline adhering to strict tenant isolation."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        storage: StorageService | None = None,
        embedder: EmbeddingService | None = None,
        chunker: DocumentChunker | None = None,
    ) -> None:
        self.session_factory = session_factory or AsyncSessionLocal
        self.storage = storage or storage_service
        self.embedder = embedder or embedding_service
        self.chunker = chunker or DocumentChunker()

    async def process_job(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
    ) -> bool:
        """Execute full ingestion pipeline for an IngestionJob record.

        Args:
            job_id: UUID of the IngestionJob to process.
            tenant_id: Verified tenant identifier for database RLS context.

        Returns:
            True if ingestion succeeded; False if failed.
        """
        async with self.session_factory() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_id)

                # 1. Fetch Job and Document under tenant context with FOR UPDATE SKIP LOCKED
                job_stmt = (
                    select(IngestionJob)
                    .where(
                        IngestionJob.tenant_id == tenant_id,
                        IngestionJob.id == job_id,
                    )
                    .with_for_update(skip_locked=True)
                )
                job = (await session.execute(job_stmt)).scalar_one_or_none()
                if not job:
                    logger.debug(
                        "Job %s could not be locked or not found for tenant %s",
                        job_id,
                        tenant_id,
                    )
                    return False

                if job.status == JobStatus.succeeded:
                    logger.info("Job %s already succeeded", job_id)
                    return True

                doc_stmt = select(Document).where(
                    Document.tenant_id == tenant_id,
                    Document.id == job.document_id,
                )
                doc = (await session.execute(doc_stmt)).scalar_one_or_none()
                if not doc:
                    logger.error(
                        "Document %s not found for job %s", job.document_id, job_id
                    )
                    job.status = JobStatus.failed
                    job.error = "Associated document not found."
                    job.updated_at = datetime.now(UTC)
                    return False

                # Check max attempts limit
                if job.attempts >= MAX_ATTEMPTS:
                    logger.warning(
                        "Job %s already reached max attempts (%d); marking failed",
                        job_id,
                        job.attempts,
                    )
                    job.status = JobStatus.failed
                    doc.status = DocumentStatus.failed
                    job.updated_at = datetime.now(UTC)
                    doc.updated_at = datetime.now(UTC)
                    return False

                # Transition job to running
                job.status = JobStatus.running
                job.attempts += 1
                job.progress = 5
                job.error = None
                job.updated_at = datetime.now(UTC)

                await session.flush()

                doc_id = doc.id
                doc_version = doc.version
                doc_title = doc.title
                storage_path = doc.storage_path
                mime_type = doc.mime_type

        # Execute processing outside transaction block to avoid long open locks
        try:
            if not storage_path:
                raise ValueError(f"Document {doc_id} has no storage_path configured.")

            # 2. Download from tenant-scoped storage (Progress: 15%)
            raw_bytes = self.storage.download_file(
                storage_path, expected_tenant_id=tenant_id
            )
            await self._update_job_progress(job_id, tenant_id, progress=15)

            # Crash Stage 1 check: during document parsing (after download, before chunking)
            if os.environ.get("CRASH_STAGE") == "1":
                print("CRASH_STAGE_1_TRIGGERED", flush=True)
                logger.info(
                    "CRASH_STAGE_1_TRIGGERED: Pausing for external forced process kill..."
                )
                time.sleep(10)

            # 3. Parse Document (Progress: 35%)
            parser = get_parser(filename=doc_title, mime_type=mime_type)
            parsed_doc = parser.parse(raw_bytes, filename=doc_title)
            await self._update_job_progress(job_id, tenant_id, progress=35)

            # 4. Chunk Document (Progress: 55%)
            generated_chunks = self.chunker.chunk_document(
                doc=parsed_doc,
                tenant_id=tenant_id,
                document_id=doc_id,
                version=doc_version,
                document_title=doc_title,
            )
            if not generated_chunks:
                raise ParserError(f"Document '{doc_title}' produced zero chunks.")
            await self._update_job_progress(job_id, tenant_id, progress=55)

            # Crash Stage 2 check: during embedding generation (between chunk batches)
            if os.environ.get("CRASH_STAGE") == "2":
                print("CRASH_STAGE_2_TRIGGERED", flush=True)
                logger.info(
                    "CRASH_STAGE_2_TRIGGERED: Pausing for external forced process kill..."
                )
                time.sleep(10)

            # 5. Generate Vector Embeddings (Progress: 80%)
            chunk_texts = [c.content for c in generated_chunks]
            embeddings = self.embedder.embed_texts(chunk_texts)
            await self._update_job_progress(job_id, tenant_id, progress=80)

            # Prepare chunk records for deterministic ON CONFLICT upsert
            chunk_records = [
                {
                    "id": c.id,
                    "tenant_id": tenant_id,
                    "document_id": doc_id,
                    "version": doc_version,
                    "chunk_index": c.chunk_index,
                    "content": c.content,
                    "embedding": embeddings[idx],
                    "page": c.page,
                    "chunk_metadata": c.chunk_metadata,
                }
                for idx, c in enumerate(generated_chunks)
            ]

            # Crash Stage 3 check: during chunk upsert (after partial chunks written, before transaction commit)
            if os.environ.get("CRASH_STAGE") == "3" and len(chunk_records) > 0:
                half = max(1, len(chunk_records) // 2)
                partial_stmt = pg_insert(Chunk).values(chunk_records[:half])
                partial_upsert = partial_stmt.on_conflict_do_update(
                    index_elements=["document_id", "version", "chunk_index"],
                    set_={
                        "content": partial_stmt.excluded.content,
                        "embedding": partial_stmt.excluded.embedding,
                        "page": partial_stmt.excluded.page,
                        "metadata": partial_stmt.excluded.metadata,
                    },
                )
                async with self.session_factory() as partial_session:
                    async with partial_session.begin():
                        await set_tenant_context(partial_session, tenant_id)
                        await partial_session.execute(partial_upsert)
                print("CRASH_STAGE_3_TRIGGERED", flush=True)
                logger.info(
                    "CRASH_STAGE_3_TRIGGERED: Partial chunks committed; pausing for external forced process kill..."
                )
                time.sleep(10)

            # 6. Database Upsert & Old Version Cleanup (Progress: 100%)
            async with self.session_factory() as session:
                async with session.begin():
                    await set_tenant_context(session, tenant_id)

                    # Deterministic native PostgreSQL ON CONFLICT DO UPDATE upsert
                    stmt = pg_insert(Chunk).values(chunk_records)
                    upsert_stmt = stmt.on_conflict_do_update(
                        index_elements=["document_id", "version", "chunk_index"],
                        set_={
                            "content": stmt.excluded.content,
                            "embedding": stmt.excluded.embedding,
                            "page": stmt.excluded.page,
                            "metadata": stmt.excluded.metadata,
                        },
                    )
                    await session.execute(upsert_stmt)

                    # Clean up any trailing chunks if re-run produced fewer chunks than prior run
                    await session.execute(
                        delete(Chunk).where(
                            Chunk.tenant_id == tenant_id,
                            Chunk.document_id == doc_id,
                            Chunk.version == doc_version,
                            Chunk.chunk_index >= len(generated_chunks),
                        )
                    )

                    # T10 Incremental Update: Purge obsolete chunks from prior versions
                    if doc_version > 1:
                        await session.execute(
                            delete(Chunk).where(
                                Chunk.tenant_id == tenant_id,
                                Chunk.document_id == doc_id,
                                Chunk.version < doc_version,
                            )
                        )
                        logger.info(
                            "Purged obsolete chunks for document %s (version < %d)",
                            doc_id,
                            doc_version,
                        )

                    # Crash Stage 4 check: after chunk persistence, before doc/job status update
                    if os.environ.get("CRASH_STAGE") == "4":
                        await session.commit()
                        print("CRASH_STAGE_4_TRIGGERED", flush=True)
                        logger.info(
                            "CRASH_STAGE_4_TRIGGERED: Chunks persisted; pausing before doc/job update..."
                        )
                        time.sleep(10)

                    # Update document status to indexed
                    doc_record = (
                        await session.execute(
                            select(Document).where(
                                Document.tenant_id == tenant_id,
                                Document.id == doc_id,
                            )
                        )
                    ).scalar_one()
                    doc_record.status = DocumentStatus.indexed
                    doc_record.updated_at = datetime.now(UTC)

                    # Update job to succeeded
                    job_record = (
                        await session.execute(
                            select(IngestionJob).where(
                                IngestionJob.tenant_id == tenant_id,
                                IngestionJob.id == job_id,
                            )
                        )
                    ).scalar_one()
                    job_record.status = JobStatus.succeeded
                    job_record.progress = 100
                    job_record.error = None
                    job_record.updated_at = datetime.now(UTC)

            logger.info(
                "Ingestion job %s completed: %d chunks indexed for document %s (v%d)",
                job_id,
                len(chunk_records),
                doc_id,
                doc_version,
            )
            return True

        except Exception as err:
            logger.error("Ingestion failed for job %s: %s", job_id, err, exc_info=True)
            await self._handle_job_failure(job_id, tenant_id, doc_id, str(err))
            return False

    async def _update_job_progress(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        progress: int,
    ) -> None:
        """Lightweight helper to update job progress in database."""
        try:
            async with self.session_factory() as session:
                async with session.begin():
                    await set_tenant_context(session, tenant_id)
                    job = (
                        await session.execute(
                            select(IngestionJob).where(
                                IngestionJob.tenant_id == tenant_id,
                                IngestionJob.id == job_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if job:
                        job.progress = progress
                        job.updated_at = datetime.now(UTC)
        except Exception as err:
            logger.warning("Could not update progress for job %s: %s", job_id, err)

    async def _handle_job_failure(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        doc_id: uuid.UUID,
        error_msg: str,
    ) -> None:
        """Record job failure, evaluate retry limits, and dead-letter when exhausted (T9)."""
        async with self.session_factory() as session:
            async with session.begin():
                await set_tenant_context(session, tenant_id)
                job = (
                    await session.execute(
                        select(IngestionJob).where(
                            IngestionJob.tenant_id == tenant_id,
                            IngestionJob.id == job_id,
                        )
                    )
                ).scalar_one_or_none()

                if not job:
                    return

                job.error = error_msg[:1000]  # bounded error text
                job.updated_at = datetime.now(UTC)

                if job.attempts >= MAX_ATTEMPTS:
                    job.status = JobStatus.failed
                    # Update document status to failed
                    doc = (
                        await session.execute(
                            select(Document).where(
                                Document.tenant_id == tenant_id,
                                Document.id == doc_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if doc:
                        doc.status = DocumentStatus.failed
                        doc.updated_at = datetime.now(UTC)
                    logger.warning(
                        "Job %s permanently failed after %d attempts (dead-letter)",
                        job_id,
                        job.attempts,
                    )
                else:
                    job.status = JobStatus.retrying
                    logger.info(
                        "Job %s marked for retry (attempt %d/%d)",
                        job_id,
                        job.attempts,
                        MAX_ATTEMPTS,
                    )


# Global singleton instance
ingestion_pipeline = IngestionPipeline()
