# Development Log

## 2026-12-20 — T6–T21 Verification & Completion
- Located Git repository root (`Multi-tenant-enterprise-RAG`) on branch `feature/T11a-acl-schema` with existing uncommitted Sprint 2 (`T6`–`T11`) and `T12` implementations.
- Fixed 3 `F841` Ruff lint errors in `tests/tools/test_real_worker_crash.py` and `tests/tools/test_scale_200_docs.py` and formatted 7 files with `black`.
- Attempted to start Docker Desktop (`docker desktop start`); `dockerDesktopLinuxEngine` pipe remained unavailable in this non-interactive session, blocking live PostgreSQL/Redis/MinIO container startup.
- Implemented **Sprint 3 (`T13`–`T16`)**:
  - `app/retrieval/reranker.py`: `CrossEncoderReranker` + `LexicalFallbackReranker` integrated into `RetrievalService.search_chunks_hybrid`.
  - `app/retrieval/qa.py` & `app/schemas/ask.py`: `build_rag_prompt`, prompt-injection sanitization, citation validation, `OpenAILLMClient`, `ExtractiveFallbackLLMClient`, and abstention (`reason="not_found"`).
  - `app/api/v1/ask.py`: `POST /v1/ask` SSE streaming (`token`, `citations`, `done`, `error`) and non-streaming JSON mode.
  - `app/retrieval/cache.py`: `TenantQueryCache` with `tenant_id` + `user_id` + tenant epoch isolation and invalidation hooks on upload/update/ACL/delete.
- Implemented **Sprint 4 (`T17`–`T21`)**:
  - `app/core/rate_limit.py` & `app/api/v1/usage.py`: Per-tenant/per-user rate limiter + `GET /v1/usage`.
  - `app/observability/logging.py`, `app/observability/metrics.py`, `GET /metrics`, `infra/prometheus/prometheus.yml`, `infra/grafana/rag-dashboard.json`.
  - `tests/load/benchmark_rag.py` & `tests/load/locustfile.py`.
  - `data/sources.csv`, `eval/generate_corpus_and_golden_set.py` (210 docs, 60 golden questions), `eval/run_eval.py`.
  - Completed all 8 ADRs (`docs/adr/001`–`008` + `009`, `010`), `scripts/demo_e2e.py`, `README.md`, and `docs/*`.
