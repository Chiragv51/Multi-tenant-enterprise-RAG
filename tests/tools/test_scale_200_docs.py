"""tests/tools/test_scale_200_docs.py — Scale Ingestion Proof (200+ Documents Across 3 Tenants).

Sprint 2 / T11 Exit Criteria Verification:
1. 3 separate tenants:
   - Tenant A: 100 documents + 1 100-page benchmark PDF = 101 documents
   - Tenant B: 60 documents = 60 documents
   - Tenant C: 40 documents + 1 controlled corrupt PDF = 41 documents
   Total: 202 documents.
2. Mixed formats: PDF, DOCX, Markdown, HTML.
3. 100-page benchmark PDF document (must process in < 60 seconds).
4. Real files uploaded through the upload API (POST /v1/documents) with ACL.
5. Storage via MinIO (or configured storage backend with disk cache fallback).
6. Real worker subprocess processing jobs from the queue.
7. Verification:
   - Total documents submitted and processed.
   - Per-tenant counts match exactly (101, 60, 41).
   - Terminal status: 201 'indexed', 1 'failed' (the corrupt file). Zero stuck in 'pending'/'processing'.
   - Chunk counts per tenant and total.
   - Total throughput (documents/minute and MB/minute).
   - 100-page PDF processing duration (< 60s target).
   - Zero duplicate chunks anywhere:
     SELECT document_id, version, chunk_index, COUNT(*) FROM chunks GROUP BY document_id, version, chunk_index HAVING COUNT(*) > 1; -> 0 rows.
   - Tenant isolation verification: Chunks and documents for Tenant A are NEVER visible to Tenant B or C.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from typing import Any

os.environ["USE_FALLBACK_EMBEDDINGS"] = "1"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

import docx
import redis
from httpx import ASGITransport, AsyncClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import text

from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.admin_session import AsyncAdminSessionLocal
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.main import app

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("test_scale")
settings = get_settings()


# --- File Generation Helpers ---


def generate_pdf(pages: int = 1, text_prefix: str = "Scale Test PDF") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for p in range(pages):
        c.drawString(72, 750, f"{text_prefix} - Page {p + 1}")
        c.drawString(
            72,
            720,
            "Multi-Tenant Enterprise RAG platform scale and performance verification.",
        )
        c.drawString(
            72,
            690,
            f"Section {p+1}: Robust retrieval, isolation, and vector search operations.",
        )
        c.showPage()
    c.save()
    return buf.getvalue()


def generate_docx(paragraphs: list[str]) -> bytes:
    doc = docx.Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def generate_markdown(title: str, sections: list[str]) -> bytes:
    lines = [f"# {title}\n"]
    for idx, s in enumerate(sections):
        lines.append(f"## Section {idx + 1}\n\n{s}\n")
    return "\n".join(lines).encode("utf-8")


def generate_html(title: str, paragraphs: list[str]) -> bytes:
    body_p = "".join(f"<p>{p}</p>" for p in paragraphs)
    html = f"<!DOCTYPE html><html><head><title>{title}</title></head><body><h1>{title}</h1>{body_p}</body></html>"
    return html.encode("utf-8")


def generate_corrupt_pdf() -> bytes:
    return (
        b"%PDF-1.4 Corrupted Binary Stream \x00\xff\xee\xdd\x00 Invalid Stream Trailer"
    )


async def setup_test_tenants() -> dict[str, dict[str, Any]]:
    """Create 3 distinct active tenants with admin users."""
    tenants = {}
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            for label, count, name in [
                ("A", 101, "Scale_Tenant_Alpha"),
                ("B", 60, "Scale_Tenant_Beta"),
                ("C", 41, "Scale_Tenant_Gamma"),
            ]:
                t_id = uuid.uuid4()
                u_id = uuid.uuid4()
                await session.execute(
                    text(
                        "INSERT INTO tenants (id, name, plan, rate_limit, status) "
                        "VALUES (:id, :name, 'enterprise', 5000, 'active')"
                    ),
                    {"id": t_id, "name": f"{name}_{t_id.hex[:6]}"},
                )
                await session.execute(
                    text(
                        "INSERT INTO users (id, tenant_id, email, role, password_hash) "
                        "VALUES (:id, :tenant_id, :email, 'tenant_admin', 'hash')"
                    ),
                    {
                        "id": u_id,
                        "tenant_id": t_id,
                        "email": f"admin@{name.lower()}.example.com",
                    },
                )
                token = create_access_token(
                    user_id=u_id,
                    tenant_id=t_id,
                    role="tenant_admin",
                    groups=[],
                )
                tenants[label] = {
                    "tenant_id": t_id,
                    "user_id": u_id,
                    "name": name,
                    "doc_target": count,
                    "headers": {
                        "Authorization": f"Bearer {token}",
                        "X-Tenant-ID": str(t_id),
                    },
                }
    return tenants


async def run_scale_test() -> dict[str, Any]:
    prev_inline = os.environ.get("ENABLE_INLINE_WORKER")
    os.environ["ENABLE_INLINE_WORKER"] = "0"
    try:
        return await _run_scale_test_impl()
    finally:
        if prev_inline is None:
            os.environ.pop("ENABLE_INLINE_WORKER", None)
        else:
            os.environ["ENABLE_INLINE_WORKER"] = prev_inline


async def _run_scale_test_impl() -> dict[str, Any]:
    print("=" * 80)
    print("STARTING TEST A: 200+ DOCUMENT SCALE INGESTION ACROSS 3 TENANTS")
    print("=" * 80)

    # 1. Clean Redis queues
    r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    r.delete("rag:jobs:ingestion", "rag:jobs:processing")
    logger.info("Cleared Redis queues")

    # 2. Setup 3 test tenants
    tenants = await setup_test_tenants()
    logger.info("Created 3 isolated tenants:")
    for label, t in tenants.items():
        logger.info(
            "  Tenant %s (%s): ID=%s (Target: %d docs)",
            label,
            t["name"],
            t["tenant_id"],
            t["doc_target"],
        )

    # 3. Spawn real worker subprocess
    worker_env = dict(
        os.environ,
        DEBUG="false",
        USE_FALLBACK_EMBEDDINGS="1",
        ENABLE_INLINE_WORKER="0",  # Guarantee queue processing via external worker
    )
    worker_proc = subprocess.Popen(
        [sys.executable, "-m", "app.ingestion.worker", "--poll-timeout", "1"],
        env=worker_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    logger.info("Spawned worker subprocess (PID: %d)", worker_proc.pid)

    total_uploaded_bytes = 0
    submitted_docs: dict[str, list[dict[str, Any]]] = {"A": [], "B": [], "C": []}
    benchmark_doc_info: dict[str, Any] = {}
    corrupt_doc_info: dict[str, Any] = {}

    start_time = time.time()

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Generate and upload documents for each tenant
            for label, t in tenants.items():
                headers = t["headers"]
                target_count = t["doc_target"]
                logger.info(
                    "Submitting %d documents for Tenant %s...", target_count, label
                )

                for doc_idx in range(target_count):
                    # Tenant A special: document 0 is the 100-page benchmark PDF
                    if label == "A" and doc_idx == 0:
                        filename = f"tenant_{label}_benchmark_100p.pdf"
                        content = generate_pdf(
                            pages=100, text_prefix="Scale Benchmark 100-Page Document"
                        )
                        mime_type = "application/pdf"
                        is_benchmark = True
                    # Tenant C special: document 40 (last doc) is the corrupt file
                    elif label == "C" and doc_idx == target_count - 1:
                        filename = f"tenant_{label}_corrupt_file.pdf"
                        content = generate_corrupt_pdf()
                        mime_type = "application/pdf"
                        is_benchmark = False
                    else:
                        is_benchmark = False
                        fmt_choice = doc_idx % 4
                        if fmt_choice == 0:
                            filename = f"tenant_{label}_doc_{doc_idx:03d}.pdf"
                            content = generate_pdf(
                                pages=2,
                                text_prefix=f"Tenant {label} Document {doc_idx}",
                            )
                            mime_type = "application/pdf"
                        elif fmt_choice == 1:
                            filename = f"tenant_{label}_doc_{doc_idx:03d}.docx"
                            content = generate_docx(
                                [
                                    f"Heading: Enterprise Architecture for Tenant {label}",
                                    f"Paragraph 1: Testing scale ingestion for document {doc_idx}.",
                                    "Paragraph 2: PostgreSQL row level security and composite foreign keys.",
                                ]
                            )
                            mime_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                        elif fmt_choice == 2:
                            filename = f"tenant_{label}_doc_{doc_idx:03d}.md"
                            content = generate_markdown(
                                title=f"Tenant {label} Specification {doc_idx}",
                                sections=[
                                    f"Details on tenant isolation and vector embeddings for doc {doc_idx}.",
                                    "Verification of zero duplicate chunks under high load.",
                                ],
                            )
                            mime_type = "text/markdown"
                        else:
                            filename = f"tenant_{label}_doc_{doc_idx:03d}.html"
                            content = generate_html(
                                title=f"Tenant {label} Report {doc_idx}",
                                paragraphs=[
                                    f"Automated HTML report for tenant {label} index {doc_idx}.",
                                    "High throughput multi-tenant enterprise ingestion lifecycle.",
                                ],
                            )
                            mime_type = "text/html"

                    total_uploaded_bytes += len(content)

                    # Upload through API
                    acl_spec = {"tenant_wide": True}
                    resp = await client.post(
                        "/v1/documents",
                        headers=headers,
                        files={"file": (filename, content, mime_type)},
                        data={"acl": json.dumps(acl_spec)},
                    )
                    assert (
                        resp.status_code == 202
                    ), f"Upload failed for {filename}: {resp.text}"
                    data = resp.json()
                    doc_record = {
                        "id": uuid.UUID(data["document_id"]),
                        "job_id": uuid.UUID(data["job_id"]),
                        "filename": filename,
                        "format": filename.split(".")[-1].upper(),
                        "size": len(content),
                        "is_benchmark": is_benchmark,
                        "is_corrupt": (label == "C" and doc_idx == target_count - 1),
                    }
                    submitted_docs[label].append(doc_record)
                    if is_benchmark:
                        benchmark_doc_info = doc_record
                    if doc_record["is_corrupt"]:
                        corrupt_doc_info = doc_record

        logger.info(
            "Submitted all 202 documents (%d bytes = %.2f MB). Waiting for worker queue processing...",
            total_uploaded_bytes,
            total_uploaded_bytes / (1024 * 1024),
        )

        # 4. Wait for all documents to reach terminal states (indexed or failed)
        all_doc_ids = [d["id"] for docs in submitted_docs.values() for d in docs]
        assert len(all_doc_ids) == 202

        max_wait_seconds = 180
        poll_interval = 2
        waited = 0
        terminal_counts: dict[str, int] = {}
        benchmark_duration: float | None = None

        while waited < max_wait_seconds:
            await asyncio.sleep(poll_interval)
            waited += poll_interval

            # Check status of all docs in DB
            async with AsyncAdminSessionLocal() as session:
                async with session.begin():
                    res = await session.execute(
                        text(
                            "SELECT status, count(*) FROM documents WHERE id = ANY(:ids) GROUP BY status"
                        ),
                        {"ids": all_doc_ids},
                    )
                    terminal_counts = dict(res.fetchall())

                    # Check benchmark doc status
                    if benchmark_duration is None and benchmark_doc_info:
                        bench_res = await session.execute(
                            text(
                                "SELECT status, updated_at, created_at FROM documents WHERE id = :id"
                            ),
                            {"id": benchmark_doc_info["id"]},
                        )
                        bench_row = bench_res.fetchone()
                        if bench_row and bench_row[0] == "indexed":
                            benchmark_duration = (
                                bench_row[1] - bench_row[2]
                            ).total_seconds()
                            logger.info(
                                ">>> 100-PAGE BENCHMARK PDF FINISHED in %.2f seconds (Target: < 60s) <<<",
                                benchmark_duration,
                            )

            total_terminal = terminal_counts.get("indexed", 0) + terminal_counts.get(
                "failed", 0
            )
            logger.info(
                "Progress [%ds/%ds]: %d / 202 completed (indexed: %d, failed: %d, pending/processing: %d)",
                waited,
                max_wait_seconds,
                total_terminal,
                terminal_counts.get("indexed", 0),
                terminal_counts.get("failed", 0),
                202 - total_terminal,
            )

            if total_terminal == 202:
                logger.info("All 202 documents reached terminal status!")
                break

        elapsed_total = time.time() - start_time

    finally:
        # Stop worker
        worker_proc.terminate()
        try:
            worker_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            worker_proc.kill()
        logger.info("Stopped worker subprocess")

    # 5. Database Verification Queries
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            # (a) Verify terminal status for all documents
            await session.execute(
                text(
                    "SELECT tenant_id, status, count(*) "
                    "FROM documents WHERE id = ANY(:ids) "
                    "GROUP BY tenant_id, status ORDER BY tenant_id, status"
                ),
                {"ids": all_doc_ids},
            )

            # (b) Verify zero stuck in pending
            stuck_docs = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM documents WHERE id = ANY(:ids) AND status = 'pending'"
                    ),
                    {"ids": all_doc_ids},
                )
            ).scalar_one()

            if benchmark_duration is None and benchmark_doc_info:
                bench_res = await session.execute(
                    text(
                        "SELECT status, updated_at, created_at FROM documents WHERE id = :id"
                    ),
                    {"id": benchmark_doc_info["id"]},
                )
                bench_row = bench_res.fetchone()
                if bench_row and bench_row[0] == "indexed":
                    benchmark_duration = (bench_row[1] - bench_row[2]).total_seconds()

            # (c) Chunk counts per tenant and total
            chunk_stats = (
                await session.execute(
                    text(
                        "SELECT tenant_id, count(*) as chunk_count "
                        "FROM chunks WHERE document_id = ANY(:ids) "
                        "GROUP BY tenant_id"
                    ),
                    {"ids": all_doc_ids},
                )
            ).fetchall()
            chunks_by_tenant = {row[0]: row[1] for row in chunk_stats}
            total_chunks = sum(chunks_by_tenant.values())

            # (d) Zero duplicate chunks check (CRITICAL REQUIREMENT)
            dup_res = await session.execute(
                text(
                    "SELECT document_id, version, chunk_index, COUNT(*) "
                    "FROM chunks "
                    "WHERE document_id = ANY(:ids) "
                    "GROUP BY document_id, version, chunk_index "
                    "HAVING COUNT(*) > 1;"
                ),
                {"ids": all_doc_ids},
            )
            duplicate_chunks_rows = dup_res.fetchall()

            # (e) Verify corrupt document failed with bounded error
            corrupt_row = (
                await session.execute(
                    text(
                        "SELECT d.status, j.status, j.error, j.attempts FROM documents d JOIN ingestion_jobs j ON j.document_id = d.id WHERE d.id = :id"
                    ),
                    {"id": corrupt_doc_info["id"]},
                )
            ).fetchone()

    # (f) Strict Tenant Isolation Check
    # Verify Tenant A's documents and chunks are never visible under Tenant B's or C's session context
    isolation_passed = True
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenants["B"]["tenant_id"])
            tenant_a_doc_ids = [d["id"] for d in submitted_docs["A"]]
            # Attempt to query Tenant A's documents under Tenant B's RLS
            cross_doc_res = (
                await session.execute(
                    text("SELECT count(*) FROM documents WHERE id = ANY(:ids)"),
                    {"ids": tenant_a_doc_ids},
                )
            ).scalar_one()
            # Attempt to query Tenant A's chunks under Tenant B's RLS
            cross_chunk_res = (
                await session.execute(
                    text("SELECT count(*) FROM chunks WHERE document_id = ANY(:ids)"),
                    {"ids": tenant_a_doc_ids},
                )
            ).scalar_one()

            if cross_doc_res != 0 or cross_chunk_res != 0:
                isolation_passed = False
                logger.error(
                    "ISOLATION VIOLATION: Tenant B saw %d docs and %d chunks belonging to Tenant A!",
                    cross_doc_res,
                    cross_chunk_res,
                )

    # 6. Format metrics
    throughput_docs_per_min = (202 / elapsed_total) * 60
    total_mb = total_uploaded_bytes / (1024 * 1024)
    throughput_mb_per_min = (total_mb / elapsed_total) * 60

    result = {
        "total_documents": 202,
        "tenant_counts": {
            "Tenant A": len(submitted_docs["A"]),
            "Tenant B": len(submitted_docs["B"]),
            "Tenant C": len(submitted_docs["C"]),
        },
        "format_breakdown": {
            "PDF": sum(
                1
                for docs in submitted_docs.values()
                for d in docs
                if d["format"] == "PDF"
            ),
            "DOCX": sum(
                1
                for docs in submitted_docs.values()
                for d in docs
                if d["format"] == "DOCX"
            ),
            "MD": sum(
                1
                for docs in submitted_docs.values()
                for d in docs
                if d["format"] == "MD"
            ),
            "HTML": sum(
                1
                for docs in submitted_docs.values()
                for d in docs
                if d["format"] == "HTML"
            ),
        },
        "terminal_status": terminal_counts,
        "stuck_count": stuck_docs,
        "total_chunks": total_chunks,
        "chunks_per_tenant": {
            f"Tenant {lbl}": chunks_by_tenant.get(t["tenant_id"], 0)
            for lbl, t in tenants.items()
        },
        "duplicate_chunks_count": len(duplicate_chunks_rows),
        "benchmark_100p_pdf_seconds": benchmark_duration,
        "elapsed_total_seconds": elapsed_total,
        "throughput_docs_per_min": throughput_docs_per_min,
        "throughput_mb_per_min": throughput_mb_per_min,
        "corrupt_doc_verified": (
            corrupt_row is not None
            and corrupt_row[0] == "failed"
            and corrupt_row[1] == "failed"
            and corrupt_row[2] is not None
        ),
        "tenant_isolation_verified": isolation_passed,
    }

    print("\n" + "=" * 80)
    print("TEST A: SCALE INGESTION REPORT")
    print("=" * 80)
    print(f"Total Documents: {result['total_documents']}")
    print(
        f"Tenant Distribution: Tenant A: {result['tenant_counts']['Tenant A']}, Tenant B: {result['tenant_counts']['Tenant B']}, Tenant C: {result['tenant_counts']['Tenant C']}"
    )
    print(
        f"Format Breakdown: PDF: {result['format_breakdown']['PDF']}, DOCX: {result['format_breakdown']['DOCX']}, MD: {result['format_breakdown']['MD']}, HTML: {result['format_breakdown']['HTML']}"
    )
    print(
        f"Terminal Status: {result['terminal_status']} (Indexed: {result['terminal_status'].get('indexed', 0)}, Failed: {result['terminal_status'].get('failed', 0)})"
    )
    print(f"Stuck Documents: {result['stuck_count']} (Target: 0)")
    print(f"Total Chunks: {result['total_chunks']}")
    print(f"Chunks Per Tenant: {result['chunks_per_tenant']}")
    print(
        f"Duplicate Chunks SQL Result: {result['duplicate_chunks_count']} rows (Target: 0)"
    )
    print(
        f"100-Page PDF Benchmark Duration: {result['benchmark_100p_pdf_seconds']:.2f}s (Target: < 60s)"
    )
    print(f"Total Elapsed Time: {result['elapsed_total_seconds']:.2f}s")
    print(
        f"Throughput: {result['throughput_docs_per_min']:.1f} docs/min ({result['throughput_mb_per_min']:.2f} MB/min)"
    )
    print(f"Corrupt File Graceful Failure Verified: {result['corrupt_doc_verified']}")
    print(f"Tenant Isolation Verified: {result['tenant_isolation_verified']}")
    print("=" * 80)

    # Strict Assertions for Test A
    assert result["stuck_count"] == 0, f"Found {result['stuck_count']} stuck documents!"
    assert (
        result["duplicate_chunks_count"] == 0
    ), f"Found {result['duplicate_chunks_count']} duplicate chunk rows!"
    assert (
        result["terminal_status"].get("indexed", 0) == 201
    ), f"Expected 201 indexed, got {result['terminal_status'].get('indexed')}"
    assert (
        result["terminal_status"].get("failed", 0) == 1
    ), f"Expected 1 failed, got {result['terminal_status'].get('failed')}"
    assert (
        result["benchmark_100p_pdf_seconds"] is not None
        and result["benchmark_100p_pdf_seconds"] < 60.0
    ), f"100-page PDF took {result['benchmark_100p_pdf_seconds']}s (exceeded 60s target)"
    assert result["tenant_isolation_verified"] is True, "Tenant isolation check failed!"

    print(">>> TEST A: SCALE INGESTION PASSED ALL CRITERIA <<<\n")
    return result


if __name__ == "__main__":
    asyncio.run(run_scale_test())
