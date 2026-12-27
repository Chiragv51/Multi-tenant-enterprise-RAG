# Sprint Status — T6 through T21

> GitHub CLI (`gh`) is unauthenticated in this environment (`gh auth login` not configured); task and milestone tracking is maintained locally in `docs/`.

## Task Matrix

| ID | Title | Sprint | Status | Implementation Summary | Relevant Tests | Commit Reference |
| --- | --- | --- | --- | --- | --- | --- |
| T6 | Upload API, MinIO, Queue & Job Status | Sprint 2 | DONE | `app/api/v1/documents.py`, `app/ingestion/storage.py`, `app/ingestion/queue.py` | `tests/ingestion/test_upload_and_jobs_api.py`, `tests/ingestion/test_storage_isolation.py` | `11163c6` + uncommitted fix |
| T7 | Multi-format Parsers (PDF/DOCX/MD/HTML) | Sprint 2 | DONE | `app/ingestion/parsers/` (`pdf_parser.py`, `docx_parser.py`, `markdown_parser.py`, `html_parser.py`) | `tests/ingestion/test_parsers.py` | `11163c6` |
| T8 | Chunking, Embeddings & Batch Upsert | Sprint 2 | DONE | `app/ingestion/chunker.py`, `app/ingestion/embeddings.py`, `app/ingestion/pipeline.py` | `tests/ingestion/test_chunker_embeddings.py` | `11163c6` |
| T9 | Idempotency, Retries & Worker Crash Recovery | Sprint 2 | DONE | `app/ingestion/worker.py`, `app/ingestion/pipeline.py` | `tests/tools/test_real_worker_crash.py`, `tests/ingestion/test_pipeline_and_lifecycle.py` | `11163c6` + uncommitted fix |
| T10 | Incremental Update, Versioning & Deletion | Sprint 2 | DONE | `app/api/v1/documents.py`, `app/ingestion/pipeline.py` | `tests/security/test_t11a_acl_schema.py`, `tests/ingestion/test_pipeline_and_lifecycle.py` | `11163c6` + uncommitted fix |
| T11 | Document ACL Creation & Management | Sprint 2 | DONE | `app/db/models/document_acl.py`, `app/schemas/acl.py`, `app/api/v1/documents.py` | `tests/security/test_t11a_acl_schema.py`, `test_t11b_upload_acl.py`, `test_t11c_acl_management.py` | `11163c6` |
| T12 | Vector, Full-Text & Hybrid Retrieval + ACL | Sprint 2 | DONE | `app/retrieval/service.py`, `app/api/v1/retrieval.py` | `tests/security/test_t12_retrieval_acl.py` | `11163c6` |
| T13 | Result Reranking | Sprint 3 | DONE | `app/retrieval/reranker.py` (`CrossEncoderReranker` + `LexicalFallbackReranker`) | `tests/retrieval/test_t13_t16_rag_pipeline.py`, live E2E | `6939331` |
| T14 | Grounded Q&A, Citations, Injection Defense & Abstention | Sprint 3 | DONE (Fallback LLM) | `app/retrieval/qa.py`, `app/schemas/ask.py` | `tests/retrieval/test_t13_t16_rag_pipeline.py`, live E2E | `6939331` |
| T15 | SSE Streaming Answer Endpoint (`/v1/ask`) | Sprint 3 | DONE | `app/api/v1/ask.py` | `tests/retrieval/test_t13_t16_rag_pipeline.py`, live E2E | `6939331` |
| T16 | Tenant-Isolated Redis Query Cache & Invalidation | Sprint 3 | DONE | `app/retrieval/cache.py`, invalidation hooks in `app/api/v1/documents.py` | `tests/retrieval/test_t13_t16_rag_pipeline.py`, live E2E | `6939331` |
| T17 | Rate Limiting & Tenant Usage Reporting | Sprint 4 | DONE | `app/core/rate_limit.py`, `app/api/v1/usage.py` | `tests/api/test_t17_t18_platform.py`, live E2E | `431cdad` |
| T18 | Observability (JSON Logs, Prometheus `/metrics`, Grafana) | Sprint 4 | DONE | `app/observability/logging.py`, `app/observability/metrics.py`, `infra/prometheus/`, `infra/grafana/` | `tests/api/test_t17_t18_platform.py`, live E2E | `431cdad` |
| T19 | Load, Concurrency & Performance Benchmarks | Sprint 4 | DONE | `tests/load/benchmark_rag.py`, `tests/load/locustfile.py` | `python -m tests.load.benchmark_rag` | `431cdad` |
| T20 | Corpus, Golden Set & Automated Ablation Study | Sprint 4 | DONE | `data/sources.csv`, `eval/generate_corpus_and_golden_set.py`, `eval/run_eval.py` | `python -m eval.run_eval` | `431cdad` |
| T21 | Architecture Docs, 8 ADRs, Roadmap & E2E Demo | Sprint 4 | DONE | `README.md`, `docs/adr/001..010`, `scripts/demo_e2e.py` | `scripts/demo_e2e.py` | `7c07668` |
