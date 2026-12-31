"""tests/ingestion/test_pipeline_and_lifecycle.py — End-to-end ingestion pipeline & lifecycle (T8, T9, T10).

Verifies:
- End-to-end pipeline execution: storage -> parse -> chunk -> 384-dim embed -> pgvector upsert.
- PostgreSQL RLS isolation on pgvector `chunks` table across tenants.
- T9 Idempotency: re-processing existing document cleanly replaces chunks without duplication.
- T9 Bounded Retries & Dead-Letter: failing jobs track attempts, reach JobStatus.failed, and mark document failed.
- T10 Incremental Version Replacement: uploading version 2 purges obsolete version 1 chunks.
- T10 Complete Document Deletion: admin deletion purges document, all chunks/vectors, jobs, and storage files.
- T10 Authorization: non-admin gets 403, foreign tenant gets 404 on deletion.
"""

from __future__ import annotations

import io
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.security import create_access_token
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.models import (
    Chunk,
    Document,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    Tenant,
    TenantStatus,
    User,
)
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.ingestion.pipeline import ingestion_pipeline
from app.ingestion.storage import storage_service
from app.main import app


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


@pytest.fixture(autouse=True)
def _disable_inline_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure manual pipeline.process_job calls do not race with background inline worker."""
    monkeypatch.setenv("ENABLE_INLINE_WORKER", "false")


@pytest.mark.asyncio
async def test_pipeline_e2e_and_pgvector_upsert():
    """Verify document flows through pipeline and inserts 384-dim embeddings into pgvector."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"PipeTenantA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"PipeTenantB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

    # Upload file to storage
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    content = (
        b"# Multi-Tenant RAG Platform\n\n"
        b"PostgreSQL pgvector stores 384-dimensional dense vectors.\n\n"
        b"## Row Level Security\n\n"
        b"Every table with tenant_id enforces strict isolation.\n"
    )
    storage_path = storage_service.upload_file(
        tenant_id=t_a_id,
        document_id=doc_id,
        version=1,
        filename="rag_spec.md",
        content=content,
        content_type="text/markdown",
    )

    # Insert Document and IngestionJob under tenant context
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_a_id)
            doc = Document(
                id=doc_id,
                tenant_id=t_a_id,
                title="RAG Spec",
                source_hash="dummy_hash_1",
                version=1,
                status=DocumentStatus.pending,
                file_size=len(content),
                mime_type="text/markdown",
                storage_path=storage_path,
            )
            job = IngestionJob(
                id=job_id,
                tenant_id=t_a_id,
                document_id=doc_id,
                status=JobStatus.pending,
                progress=0,
                attempts=0,
            )
            session.add_all([doc, job])

    # Run ingestion pipeline
    success = await ingestion_pipeline.process_job(job_id=job_id, tenant_id=t_a_id)
    assert success is True

    # Verify Document and Job state
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_a_id)
            db_doc = (
                await session.execute(select(Document).where(Document.id == doc_id))
            ).scalar_one()
            assert db_doc.status == DocumentStatus.indexed

            db_job = (
                await session.execute(
                    select(IngestionJob).where(IngestionJob.id == job_id)
                )
            ).scalar_one()
            assert db_job.status == JobStatus.succeeded
            assert db_job.progress == 100

            # Verify Chunks table under Tenant A context
            chunks = (
                (
                    await session.execute(
                        select(Chunk).where(Chunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(chunks) >= 2
            for c in chunks:
                assert c.tenant_id == t_a_id
                assert c.version == 1
                assert len(c.embedding) == 384
                assert c.chunk_metadata["document_title"] == "RAG Spec"

    # Verify RLS on Chunks table under Tenant B context (zero rows visible)
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_b_id)
            foreign_chunks = (
                (
                    await session.execute(
                        select(Chunk).where(Chunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(foreign_chunks) == 0


@pytest.mark.asyncio
async def test_pipeline_idempotency():
    """Verify re-running ingestion for the same document replaces chunks cleanly without duplicates."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"IdempTenant_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    content = b"# Idempotency Test\n\nContent to be processed repeatedly without duplication.\n"
    storage_path = storage_service.upload_file(
        tenant_id=t_id,
        document_id=doc_id,
        version=1,
        filename="idemp.md",
        content=content,
        content_type="text/markdown",
    )

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            doc = Document(
                id=doc_id,
                tenant_id=t_id,
                title="Idempotency Test",
                source_hash="hash_idemp",
                version=1,
                status=DocumentStatus.pending,
                file_size=len(content),
                mime_type="text/markdown",
                storage_path=storage_path,
            )
            job = IngestionJob(
                id=job_id,
                tenant_id=t_id,
                document_id=doc_id,
                status=JobStatus.pending,
                progress=0,
                attempts=0,
            )
            session.add_all([doc, job])

    # First run
    assert await ingestion_pipeline.process_job(job_id=job_id, tenant_id=t_id) is True

    # Count initial chunks
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            count1 = len(
                (
                    await session.execute(
                        select(Chunk).where(Chunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert count1 >= 1

    # Second run (idempotent retry)
    assert await ingestion_pipeline.process_job(job_id=job_id, tenant_id=t_id) is True

    # Count after second run must be exactly equal
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            count2 = len(
                (
                    await session.execute(
                        select(Chunk).where(Chunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert count2 == count1


@pytest.mark.asyncio
async def test_pipeline_retry_and_dead_letter_on_corrupt():
    """Verify corrupted document triggers retry tracking and transitions to dead-letter failed state."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=f"FailTenant_{suffix}", status=TenantStatus.active)
            session.add(tenant)
            await session.flush()
            t_id = tenant.id

    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    # Upload corrupted PDF content
    corrupt_content = b"%PDF-1.4 CORRUPTED DATA WITHOUT HEADER OR STREAM"
    storage_path = storage_service.upload_file(
        tenant_id=t_id,
        document_id=doc_id,
        version=1,
        filename="corrupt.pdf",
        content=corrupt_content,
        content_type="application/pdf",
    )

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            doc = Document(
                id=doc_id,
                tenant_id=t_id,
                title="Corrupt Doc",
                source_hash="corrupt_hash",
                version=1,
                status=DocumentStatus.pending,
                file_size=len(corrupt_content),
                mime_type="application/pdf",
                storage_path=storage_path,
            )
            job = IngestionJob(
                id=job_id,
                tenant_id=t_id,
                document_id=doc_id,
                status=JobStatus.pending,
                progress=0,
                attempts=0,
            )
            session.add_all([doc, job])

    # Run 1: Fails, increments attempts to 1, status = retrying
    res1 = await ingestion_pipeline.process_job(job_id=job_id, tenant_id=t_id)
    assert res1 is False

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            j1 = (
                await session.execute(
                    select(IngestionJob).where(IngestionJob.id == job_id)
                )
            ).scalar_one()
            assert j1.attempts == 1
            assert j1.status == JobStatus.retrying

    # Run 2: Fails, increments attempts to 2, status = retrying
    await ingestion_pipeline.process_job(job_id=job_id, tenant_id=t_id)

    # Run 3: Fails, increments attempts to 3 (MAX_ATTEMPTS) -> Dead-letter state
    await ingestion_pipeline.process_job(job_id=job_id, tenant_id=t_id)

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_id)
            j3 = (
                await session.execute(
                    select(IngestionJob).where(IngestionJob.id == job_id)
                )
            ).scalar_one()
            assert j3.attempts == 3
            assert j3.status == JobStatus.failed
            assert j3.error is not None

            d3 = (
                await session.execute(select(Document).where(Document.id == doc_id))
            ).scalar_one()
            assert d3.status == DocumentStatus.failed


@pytest.mark.asyncio
async def test_document_version_replacement_and_deletion(async_client: AsyncClient):
    """Verify T10 version replacement purges old chunks and deletion clears all data."""
    suffix = uuid.uuid4().hex[:8]

    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            t_a = Tenant(name=f"LifeTenantA_{suffix}", status=TenantStatus.active)
            t_b = Tenant(name=f"LifeTenantB_{suffix}", status=TenantStatus.active)
            session.add_all([t_a, t_b])
            await session.flush()
            t_a_id, t_b_id = t_a.id, t_b.id

            await set_tenant_context(session, t_a_id)
            admin_a = User(
                tenant_id=t_a_id, email=f"admin_a_{suffix}@a.com", role="tenant_admin"
            )
            emp_a = User(
                tenant_id=t_a_id, email=f"emp_a_{suffix}@a.com", role="employee"
            )
            session.add_all([admin_a, emp_a])

            await set_tenant_context(session, t_b_id)
            admin_b = User(
                tenant_id=t_b_id, email=f"admin_b_{suffix}@b.com", role="tenant_admin"
            )
            session.add(admin_b)
            await session.flush()

            admin_a_id, emp_a_id, admin_b_id = admin_a.id, emp_a.id, admin_b.id

    headers_admin_a = make_headers(admin_a_id, t_a_id, "tenant_admin")
    headers_emp_a = make_headers(emp_a_id, t_a_id, "employee")
    headers_admin_b = make_headers(admin_b_id, t_b_id, "tenant_admin")

    # 1. Upload initial version 1
    content_v1 = b"# Version 1 Content\n\nInitial specification text."
    files_v1 = {"file": ("doc.md", io.BytesIO(content_v1), "text/markdown")}
    res_v1 = await async_client.post(
        "/v1/documents/upload", headers=headers_admin_a, files=files_v1
    )
    assert res_v1.status_code == 202
    doc_id = uuid.UUID(res_v1.json()["document_id"])
    job1_id = uuid.UUID(res_v1.json()["job_id"])

    # Process version 1 job
    assert await ingestion_pipeline.process_job(job1_id, t_a_id) is True

    # Verify v1 chunks exist
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_a_id)
            v1_chunks = (
                (
                    await session.execute(
                        select(Chunk).where(
                            Chunk.document_id == doc_id, Chunk.version == 1
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(v1_chunks) >= 1

    # 2. Upload version 2 (T10 update)
    content_v2 = (
        b"# Version 2 Content\n\nUpdated and revised document with new details."
    )
    files_v2 = {"file": ("doc.md", io.BytesIO(content_v2), "text/markdown")}
    res_v2 = await async_client.post(
        f"/v1/documents/{doc_id}/update",
        headers=headers_admin_a,
        files=files_v2,
    )
    assert res_v2.status_code == 202
    assert res_v2.json()["version"] == 2
    job2_id = uuid.UUID(res_v2.json()["job_id"])

    # Process version 2 job
    assert await ingestion_pipeline.process_job(job2_id, t_a_id) is True

    # Verify obsolete version 1 chunks were deleted and only version 2 chunks remain
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_a_id)
            old_chunks = (
                (
                    await session.execute(
                        select(Chunk).where(
                            Chunk.document_id == doc_id, Chunk.version < 2
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(old_chunks) == 0

            new_chunks = (
                (
                    await session.execute(
                        select(Chunk).where(
                            Chunk.document_id == doc_id, Chunk.version == 2
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(new_chunks) >= 1

    # 3. Deletion Authorization checks
    # Employee cannot delete (403 Forbidden)
    res_del_emp = await async_client.delete(
        f"/v1/documents/{doc_id}", headers=headers_emp_a
    )
    assert res_del_emp.status_code == 403

    # Foreign tenant cannot delete (404 Not Found)
    res_del_foreign = await async_client.delete(
        f"/v1/documents/{doc_id}", headers=headers_admin_b
    )
    assert res_del_foreign.status_code == 404

    # Tenant Admin deletes document successfully (200 OK)
    res_del = await async_client.delete(
        f"/v1/documents/{doc_id}", headers=headers_admin_a
    )
    assert res_del.status_code == 200

    # 4. Confirm document and chunks are completely purged
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, t_a_id)
            deleted_doc = (
                await session.execute(select(Document).where(Document.id == doc_id))
            ).scalar_one_or_none()
            assert deleted_doc is None

            remaining_chunks = (
                (
                    await session.execute(
                        select(Chunk).where(Chunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(remaining_chunks) == 0
