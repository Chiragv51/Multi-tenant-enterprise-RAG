# Test, Benchmark & Evaluation Results

## 1. Automated Test Suite (Latest Run)

- **Static Checks:**
  - `ruff check .`: **PASS** (0 errors)
  - `black --check .`: **PASS** (111 files unchanged)
- **Offline Unit, API, Ingestion, Retrieval & Security Suite:**
  - Command: `pytest -q tests/test_architecture.py tests/test_health.py tests/test_security.py tests/ingestion/test_parsers.py tests/ingestion/test_chunker_embeddings.py tests/retrieval/test_t13_t16_rag_pipeline.py tests/api/test_t17_t18_platform.py`
  - Result: **70 passed, 0 failed, 0 skipped**
- **Live PostgreSQL / Redis / MinIO Integration & Security Suite:**
  - Status: **BLOCKED in current environment** — Docker Desktop (`dockerDesktopLinuxEngine`) could not be started in this non-interactive session, so PostgreSQL (port 5433), Redis (port 6379), and MinIO (port 9000) were unavailable.
  - Affected suites (require running `docker compose up -d` + `alembic upgrade head` + `python infra/postgres/apply_roles.py`):
    - `tests/test_migrations.py`, `tests/test_session.py`, `tests/api/test_auth.py`, `tests/api/test_api_keys.py`, `tests/api/test_t4b_rbac.py`, `tests/api/test_t4e_cleanup.py`
    - `tests/ingestion/test_upload_and_jobs_api.py`, `tests/ingestion/test_storage_isolation.py`, `tests/ingestion/test_pipeline_and_lifecycle.py`
    - `tests/security/test_*` (RLS, ACL, T11a/b/c, T12)
    - `tests/tools/test_scale_200_docs.py` (200+ doc ingestion)
    - `tests/tools/test_real_worker_crash.py` (worker crash/restart)

## 2. Concurrency & Latency Benchmark (T19)

Command: `python -m tests.load.benchmark_rag --concurrency 20 --requests 100`

| Metric | Observed Value |
| --- | --- |
| Total Requests | 100 |
| Concurrency | 20 |
| Errors | 0 |
| p50 Latency | 19.68 ms |
| p95 Latency | 85.34 ms |
| p99 Latency | 86.06 ms |
| Throughput | 464.59 req/s |

## 3. RAG Evaluation & Ablation Study (T20)

Corpus: 210 documents across 3 tenants (`CityCare`, `SecureLife`, `TechNova`), 60 golden questions (30 direct, 12 multi-chunk, 9 abstention, 9 permission-trap) using `BAAI/bge-small-en-v1.5`.
Command: `python -m eval.run_eval` (`eval/ablation_results.json`)

| Setup | Recall@5 | MRR | Abstention & ACL Accuracy | p95 Latency (ms) | Cost / Query |
| --- | --- | --- | --- | --- | --- |
| Vector only | 0.4524 | 0.2167 | 1.0000 | 33.77 | \$0.00 |
| + Full-text hybrid (RRF) | 0.8571 | 0.5183 | 1.0000 | 50.46 | \$0.00 |
| + Reranker | 0.9286 | 0.6754 | 1.0000 | 33.19 | \$0.00 |
| + Heading-aware chunking | 0.9762 | 0.6389 | 1.0000 | 39.93 | \$0.00 |
