# Test, Benchmark & Evaluation Results

## 1. Live Infrastructure Verification (2026-12-27)

- **Containers (`docker compose ps`):** `rag_postgres` (`pgvector/pgvector:pg16`), `rag_redis` (`redis:7-alpine`), `rag_minio` (`cgr.dev/chainguard/minio:latest`) — all **healthy**.
- **Alembic:** `0007 (head)`.
- **DB Roles:** `rag_app` (`rolsuper=False, rolbypassrls=False`), `rag_platform_admin` (`rolsuper=False, rolbypassrls=False`).
- **MinIO S3 Roundtrip (`StorageService`):** Upload, download, bucket check (`tenant-documents`), and delete **PASS**.

## 2. Live 200+ Document Scale Ingestion (`tests/tools/test_scale_200_docs.py`)

- **Submitted:** 202 documents across 3 tenants (Tenant A: 101, Tenant B: 60, Tenant C: 41; PDF: 52, DOCX: 50, MD: 50, HTML: 50).
- **Result:** **201 indexed, 1 failed (intentional corrupt PDF dead-lettered), 0 stuck**.
- **Chunks Created:** 450 (Tenant A: 275, Tenant B: 105, Tenant C: 70).
- **Duplicate Chunks:** **0**.
- **100-Page PDF Benchmark:** **3.40s** (Target: `< 60s`).
- **Total Elapsed Time:** **31.12s** (389.5 docs/min).
- **Tenant Isolation Verified:** **True**.

## 3. Live Worker Crash Recovery (`tests/tools/test_real_worker_crash.py`)

- Hard process kills (`proc.kill()`) across all 4 pipeline stages + poisonous document dead-lettering: **PASS** (0 duplicate chunks, 0 lost jobs, ACL intact).

## 4. Live RAG & Platform E2E (PostgreSQL + Redis + MinIO)

- Hybrid + rerank search, `/v1/ask` grounded citations & SSE (`token`, `citations`, `done`), Redis cache miss→hit & cross-tenant isolation, ACL abstention, delete+cache invalidation, `/v1/usage`, `/metrics`, `X-Request-ID`, and Redis `429` rate limiting: **PASS**.
- **External LLM API:** **BLOCKED** (no `LLM_API_KEY` configured; `ExtractiveFallbackLLMClient` verified).

## 5. Offline Concurrency Benchmark (T19)

Command: `python -m tests.load.benchmark_rag --concurrency 20 --requests 100` (ASGI `/metrics` endpoint)

| Metric | Observed Value |
| --- | --- |
| Total Requests / Errors | 100 / 0 |
| Concurrency | 20 |
| p50 / p95 / p99 Latency | 19.68 ms / 85.34 ms / 86.06 ms |
| Throughput | 464.59 req/s |

## 6. RAG Evaluation & Ablation Study (T20)

Corpus: 210 documents across 3 tenants, 60 golden questions using `BAAI/bge-small-en-v1.5` (`eval/ablation_results.json`):

| Setup | Recall@5 | MRR | Abstention & ACL Accuracy | p95 Latency (ms) | Cost / Query |
| --- | --- | --- | --- | --- | --- |
| Vector only | 0.4524 | 0.2167 | 1.0000 | 33.77 | \$0.00 |
| + Full-text hybrid (RRF) | 0.8571 | 0.5183 | 1.0000 | 50.46 | \$0.00 |
| + Reranker | 0.9286 | 0.6754 | 1.0000 | 33.19 | \$0.00 |
| + Heading-aware chunking | 0.9762 | 0.6389 | 1.0000 | 39.93 | \$0.00 |
