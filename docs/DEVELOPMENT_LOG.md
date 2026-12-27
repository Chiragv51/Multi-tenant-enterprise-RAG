# Development Log

## 2026-12-27 — Final Exit Sprint (T1–T21 Live Infrastructure Verification)
- Verified `cgr.dev/chainguard/minio:latest` in `docker-compose.yml`, `rag_postgres`, `rag_redis`, and `rag_minio` all healthy (`alembic current` = `0007 (head)`), least-privilege DB roles (`rag_app`, `rag_platform_admin` with `NOSUPERUSER`, `NOBYPASSRLS`), Redis ping, and MinIO S3 roundtrip.
- Diagnosed and fixed 3 live integration root causes:
  1. `app/api/v1/documents.py`: Committed DB transaction and invalidated tenant cache before `ingestion_queue.enqueue_job(...)` so inline/worker tasks never race against uncommitted `IngestionJob`/`Document` version updates (`test_t10_document_version_update_preserves_acls` now PASS).
  2. `tests/tools/test_real_worker_crash.py`: Renamed helper functions (`_run_crash_stage`, `_run_poisonous_dead_letter`) and added `test_real_worker_crash_and_dead_letter()` pytest entrypoint so `pytest` executes all 4 crash recovery stages + dead-lettering cleanly.
  3. `tests/tools/test_scale_200_docs.py` & `app/ingestion/worker.py`: Eliminated Windows 64KB subprocess pipe deadlock (`DEVNULL`) and added DB-checked `JobStatus.retrying` re-queueing in daemon worker mode (`max_jobs is None`) so 202-doc scale ingestion completes in 31.12s (201 indexed, 1 corrupt dead-lettered, 0 stuck, 0 duplicate chunks).
- Executed live Phase 4 & 5 E2E verification against PostgreSQL, Redis, and MinIO: hybrid+rerank search, `/v1/ask` citations & SSE streaming, Redis query cache miss→hit & tenant isolation, ACL abstention, delete+cache invalidation, `/v1/usage`, `/metrics`, `X-Request-ID`, and Redis-backed `429` rate limiting. (External OpenAI LLM API not tested because `LLM_API_KEY` is unset; `ExtractiveFallbackLLMClient` verified.)
- Re-ran full `pytest -v --tb=short`, `ruff check .`, `black --check .`, and `git diff --check`.
