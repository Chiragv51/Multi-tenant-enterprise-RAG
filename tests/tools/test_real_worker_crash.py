"""tests/tools/test_real_worker_crash.py — Real Worker Crash & Idempotency Proof (T11).

Executes REAL OS forced process termination (proc.kill() / SIGKILL) across 4 distinct crash points:
  - Crash Stage 1: During document parsing (after download, before chunking)
  - Crash Stage 2: During embedding generation (between chunk batches)
  - Crash Stage 3: During chunk upsert (after partial chunks written, before transaction commit)
  - Crash Stage 4: After chunk persistence, before document/job status update
Plus:
  - Poisonous document bounded retry and dead-letter verification.

Verifies:
  - Worker detects and recovers uncompleted jobs.
  - Jobs resume and retry cleanly.
  - Document reaches terminal state 'indexed'.
  - Final chunk count matches clean baseline exactly.
  - Zero duplicate chunks in the database:
    SELECT document_id, version, chunk_index, COUNT(*) FROM chunks GROUP BY document_id, version, chunk_index HAVING COUNT(*) > 1; -> 0 rows.
  - Document ACLs remain intact and consistent.
  - Attempt counter incremented (attempts > 1).
  - Dead-letter handling bounds retries on persistent errors.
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

import pytest

os.environ["USE_FALLBACK_EMBEDDINGS"] = "1"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

import redis
from httpx import ASGITransport, AsyncClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import text

from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.admin_session import AsyncAdminSessionLocal
from app.main import app

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("test_crash")
settings = get_settings()


def generate_multipage_pdf(pages: int = 5, prefix: str = "Crash Test Doc") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for p in range(pages):
        c.drawString(72, 750, f"{prefix} - Page {p + 1}")
        c.drawString(
            72, 720, "Idempotency and worker crash resilience evaluation page content."
        )
        c.drawString(
            72,
            690,
            "Ensuring no duplicate chunks are generated when process is killed forcefully.",
        )
        c.showPage()
    c.save()
    return buf.getvalue()


def generate_corrupt_payload() -> bytes:
    return b"%PDF-1.4\nPOISONOUS_PAYLOAD_CORRUPT_BYTES\x00\xff\xee\xdd\x00"


async def setup_test_tenant(name: str) -> dict[str, Any]:
    t_id = uuid.uuid4()
    u_id = uuid.uuid4()
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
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
    return {
        "tenant_id": t_id,
        "user_id": u_id,
        "headers": {
            "Authorization": f"Bearer {token}",
            "X-Tenant-ID": str(t_id),
        },
    }


async def run_clean_baseline_count(content: bytes, filename: str) -> int:
    """Determine expected chunk count by parsing and chunking once."""
    from app.ingestion.chunker import DocumentChunker
    from app.ingestion.parsers.factory import get_parser

    parser = get_parser(filename=filename, mime_type="application/pdf")
    parsed = parser.parse(content, filename=filename)
    chunker = DocumentChunker()
    chunks = chunker.chunk_document(
        doc=parsed,
        tenant_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        version=1,
    )
    return len(chunks)


async def _run_crash_stage(stage_num: int, baseline_chunks: int) -> dict[str, Any]:
    print(f"\n--- EXECUTING TEST B: CRASH STAGE {stage_num} ---")
    r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    r.delete("rag:jobs:ingestion", "rag:jobs:processing")

    tenant = await setup_test_tenant(f"Crash_Stage_{stage_num}")
    headers = tenant["headers"]

    content = generate_multipage_pdf(pages=6, prefix=f"Stage {stage_num} Crash Doc")
    filename = f"stage_{stage_num}_test.pdf"

    # 1. Upload document via API
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        acl_spec = {"tenant_wide": True}
        resp = await client.post(
            "/v1/documents",
            headers=headers,
            files={"file": (filename, content, "application/pdf")},
            data={"acl": json.dumps(acl_spec)},
        )
        assert resp.status_code == 202, f"Upload failed: {resp.text}"
        data = resp.json()
        doc_id = uuid.UUID(data["document_id"])
        job_id = uuid.UUID(data["job_id"])

    logger.info("Uploaded doc %s (job %s)", doc_id, job_id)

    # 2. Spawn worker configured to trigger Stage {stage_num} crash
    worker_env = dict(
        os.environ,
        CRASH_STAGE=str(stage_num),
        USE_FALLBACK_EMBEDDINGS="1",
        ENABLE_INLINE_WORKER="0",
    )
    worker_proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "app.ingestion.worker", "--poll-timeout", "1"],
        env=worker_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    logger.info(
        "Spawned worker process PID=%d (configured for Stage %d crash)",
        worker_proc.pid,
        stage_num,
    )

    target_marker = f"CRASH_STAGE_{stage_num}_TRIGGERED"
    marker_seen = False
    start_wait = time.time()

    # Read stdout until the marker is output
    while time.time() - start_wait < 30:
        line = worker_proc.stdout.readline()
        if not line:
            if worker_proc.poll() is not None:
                break
            await asyncio.sleep(0.1)
            continue
        line_clean = line.strip()
        logger.info("[Worker PID %d Output] %s", worker_proc.pid, line_clean)
        if target_marker in line_clean:
            marker_seen = True
            break

    assert marker_seen, f"Worker never output marker {target_marker} within timeout!"
    logger.info("Detected %s! FORCING HARD KILL (proc.kill())...", target_marker)

    # 3. REAL HARD PROCESS TERMINATION
    worker_proc.kill()
    worker_proc.wait(timeout=5)
    assert worker_proc.poll() is not None, "Worker process failed to terminate!"
    logger.info(
        "Worker process PID=%d successfully killed forcefully (exitcode=%s)",
        worker_proc.pid,
        worker_proc.returncode,
    )

    # 4. Verify intermediate database state before restart
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            doc_row = (
                await session.execute(
                    text("SELECT status FROM documents WHERE id = :id"),
                    {"id": doc_id},
                )
            ).fetchone()
            job_row = (
                await session.execute(
                    text("SELECT status, attempts FROM ingestion_jobs WHERE id = :id"),
                    {"id": job_id},
                )
            ).fetchone()
            chunks_count_pre = (
                await session.execute(
                    text("SELECT count(*) FROM chunks WHERE document_id = :id"),
                    {"id": doc_id},
                )
            ).scalar_one()

    logger.info(
        "Intermediate State post-kill: doc_status=%s, job_status=%s, attempts=%s, chunks_in_db=%d",
        doc_row[0],
        job_row[0],
        job_row[1],
        chunks_count_pre,
    )
    assert (
        doc_row[0] != "indexed"
    ), f"Document should NOT be indexed immediately after crash in stage {stage_num}!"

    # 5. Restart worker in clean recovery mode (without CRASH_STAGE)
    logger.info("Restarting worker to test recovery from crash stage %d...", stage_num)
    recovery_env = dict(
        os.environ,
        USE_FALLBACK_EMBEDDINGS="1",
        ENABLE_INLINE_WORKER="0",
    )
    recovery_env.pop("CRASH_STAGE", None)

    recovery_proc = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "app.ingestion.worker",
            "--max-jobs",
            "1",
            "--poll-timeout",
            "1",
        ],
        env=recovery_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    rec_out, _ = recovery_proc.communicate(timeout=45)
    logger.info("[Recovery Worker Output]\n%s", rec_out)

    # 6. Verify post-recovery database state
    async with AsyncAdminSessionLocal() as session:
        async with session.begin():
            final_doc = (
                await session.execute(
                    text("SELECT status FROM documents WHERE id = :id"),
                    {"id": doc_id},
                )
            ).fetchone()
            final_job = (
                await session.execute(
                    text(
                        "SELECT status, attempts, error FROM ingestion_jobs WHERE id = :id"
                    ),
                    {"id": job_id},
                )
            ).fetchone()
            final_chunks_count = (
                await session.execute(
                    text("SELECT count(*) FROM chunks WHERE document_id = :id"),
                    {"id": doc_id},
                )
            ).scalar_one()
            # CRITICAL DUPLICATE CHECK
            dup_check = (
                await session.execute(
                    text(
                        "SELECT document_id, version, chunk_index, COUNT(*) "
                        "FROM chunks WHERE document_id = :id "
                        "GROUP BY document_id, version, chunk_index HAVING COUNT(*) > 1;"
                    ),
                    {"id": doc_id},
                )
            ).fetchall()
            # ACL CHECK
            acl_count = (
                await session.execute(
                    text("SELECT count(*) FROM document_acl WHERE document_id = :id"),
                    {"id": doc_id},
                )
            ).scalar_one()

    stage_result = {
        "stage": stage_num,
        "kill_mechanism": "proc.kill() / forced process termination",
        "pre_recovery_status": {
            "doc": doc_row[0],
            "job": job_row[0],
            "chunks": chunks_count_pre,
        },
        "final_doc_status": final_doc[0],
        "final_job_status": final_job[0],
        "final_attempts": final_job[1],
        "baseline_chunks": baseline_chunks,
        "final_chunks": final_chunks_count,
        "duplicate_chunks_rows": len(dup_check),
        "acl_intact": (acl_count >= 1),
    }

    print(
        f"Stage {stage_num} Result Summary: doc={final_doc[0]}, job={final_job[0]}, attempts={final_job[1]}, chunks={final_chunks_count}/{baseline_chunks}, duplicate_rows={len(dup_check)}"
    )

    assert (
        final_doc[0] == "indexed"
    ), f"Document failed to reach 'indexed': got {final_doc[0]}"
    assert (
        final_job[0] == "succeeded"
    ), f"Job failed to reach 'succeeded': got {final_job[0]}"
    assert final_job[1] > 1, f"Expected attempts > 1, got {final_job[1]}"
    assert (
        final_chunks_count == baseline_chunks
    ), f"Chunk count mismatch: expected {baseline_chunks}, got {final_chunks_count}"
    assert len(dup_check) == 0, f"DUPLICATE CHUNKS DETECTED: {dup_check}"
    assert stage_result["acl_intact"] is True, "Document ACL was missing or corrupted!"

    return stage_result


async def _run_poisonous_dead_letter() -> dict[str, Any]:
    print(
        "\n--- EXECUTING TEST B: POISONOUS DOCUMENT DEAD-LETTER & BOUNDED RETRIES ---"
    )
    r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    r.delete("rag:jobs:ingestion", "rag:jobs:processing")

    tenant = await setup_test_tenant("DeadLetter_Tenant")
    t_id = tenant["tenant_id"]
    headers = tenant["headers"]

    content = generate_corrupt_payload()
    filename = "poisonous_file.pdf"

    # Upload via API
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        acl_spec = {"tenant_wide": True}
        resp = await client.post(
            "/v1/documents",
            headers=headers,
            files={"file": (filename, content, "application/pdf")},
            data={"acl": json.dumps(acl_spec)},
        )
        assert resp.status_code == 202
        data = resp.json()
        doc_id = uuid.UUID(data["document_id"])
        job_id = uuid.UUID(data["job_id"])

    logger.info("Uploaded poisonous document %s (job %s)", doc_id, job_id)

    # Run worker to process all retries until max attempts reached
    # Max attempts is 3, so running worker with max_jobs=3 will exhaust retries
    worker_env = dict(
        os.environ,
        USE_FALLBACK_EMBEDDINGS="1",
        ENABLE_INLINE_WORKER="0",
    )
    worker_env.pop("CRASH_STAGE", None)

    for attempt in range(1, 4):
        logger.info("Executing worker pass %d for poisonous document...", attempt)
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-m",
                "app.ingestion.worker",
                "--max-jobs",
                "1",
                "--poll-timeout",
                "1",
            ],
            env=worker_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        out, _ = proc.communicate(timeout=20)
        logger.info("[Worker Pass %d Output]\n%s", attempt, out)

        # Check job status in DB
        async with AsyncAdminSessionLocal() as session:
            async with session.begin():
                j_row = (
                    await session.execute(
                        text(
                            "SELECT status, attempts, error FROM ingestion_jobs WHERE id = :id"
                        ),
                        {"id": job_id},
                    )
                ).fetchone()
                d_row = (
                    await session.execute(
                        text("SELECT status FROM documents WHERE id = :id"),
                        {"id": doc_id},
                    )
                ).fetchone()

        logger.info(
            "Pass %d state: job_status=%s, attempts=%s, doc_status=%s",
            attempt,
            j_row[0],
            j_row[1],
            d_row[0],
        )
        if j_row[0] == "failed":
            break
        # If retrying, requeue payload to test subsequent retry
        payload = json.dumps(
            {"job_id": str(job_id), "tenant_id": str(t_id), "document_id": str(doc_id)}
        )
        r.rpush("rag:jobs:ingestion", payload)

    assert j_row[0] == "failed", f"Expected job status 'failed', got {j_row[0]}"
    assert d_row[0] == "failed", f"Expected document status 'failed', got {d_row[0]}"
    assert j_row[1] >= 3, f"Expected attempts >= 3, got {j_row[1]}"
    assert j_row[2] is not None and len(j_row[2]) > 0, "Error message was not recorded!"

    logger.info(
        "Poisonous document dead-lettered after %d attempts with error: '%s'",
        j_row[1],
        j_row[2][:100],
    )

    return {
        "poisonous_doc_id": str(doc_id),
        "job_id": str(job_id),
        "doc_status": d_row[0],
        "job_status": j_row[0],
        "attempts": j_row[1],
        "error_recorded": j_row[2],
        "bounded_retry_passed": True,
    }


async def run_all_crash_tests() -> dict[str, Any]:
    prev_inline = os.environ.get("ENABLE_INLINE_WORKER")
    os.environ["ENABLE_INLINE_WORKER"] = "0"
    try:
        return await _run_all_crash_tests_impl()
    finally:
        if prev_inline is None:
            os.environ.pop("ENABLE_INLINE_WORKER", None)
        else:
            os.environ["ENABLE_INLINE_WORKER"] = prev_inline


async def _run_all_crash_tests_impl() -> dict[str, Any]:
    print("=" * 80)
    print("STARTING TEST B: REAL WORKER CRASH & IDEMPOTENCY RECOVERY PROOF")
    print("=" * 80)

    # Compute expected clean baseline chunk count for 6-page PDF
    sample_content = generate_multipage_pdf(pages=6, prefix="Baseline Calc")
    baseline_chunk_count = await run_clean_baseline_count(
        sample_content, "baseline.pdf"
    )
    logger.info(
        "Determined clean baseline chunk count for 6-page PDF: %d chunks",
        baseline_chunk_count,
    )

    stage_results = []
    for stage in [1, 2, 3, 4]:
        res = await _run_crash_stage(stage, baseline_chunks=baseline_chunk_count)
        stage_results.append(res)

    dead_letter_res = await _run_poisonous_dead_letter()

    print("\n" + "=" * 80)
    print("TEST B: WORKER CRASH & IDEMPOTENCY FINAL REPORT")
    print("=" * 80)
    for sr in stage_results:
        print(
            f"Stage {sr['stage']}: Kill={sr['kill_mechanism']} | PreCrash={sr['pre_recovery_status']} | FinalDoc={sr['final_doc_status']} | FinalJob={sr['final_job_status']} | Attempts={sr['final_attempts']} | Chunks={sr['final_chunks']} (Target: {sr['baseline_chunks']}) | DupRows={sr['duplicate_chunks_rows']} | ACL={sr['acl_intact']}"
        )
    print(
        f"Dead Letter Test: Doc={dead_letter_res['doc_status']}, Job={dead_letter_res['job_status']}, Attempts={dead_letter_res['attempts']}, ErrorLogged={dead_letter_res['error_recorded'][:60]}..."
    )
    print("=" * 80)
    print(">>> TEST B: ALL CRASH STAGES & RECOVERY PASSED CLEANLY <<<\n")

    return {
        "stage_results": stage_results,
        "dead_letter_result": dead_letter_res,
        "verdict": "PASS",
    }


@pytest.mark.asyncio
async def test_real_worker_crash_and_dead_letter() -> None:
    """Pytest entrypoint verifying all 4 worker crash stages and dead-lettering."""
    result = await run_all_crash_tests()
    assert result["verdict"] == "PASS"


if __name__ == "__main__":
    asyncio.run(run_all_crash_tests())
