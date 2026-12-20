# Project Roadmap — Multi-Tenant Enterprise Knowledge Search (RAG) Platform

**Repository:** `Chiragv51/Multi-tenant-enterprise-RAG`

## Milestones

| Milestone | Scope | Status | Target Exit Criteria |
| --- | --- | --- | --- |
| Sprint 1 — Security and Tenant Foundation | T1–T5 | DONE | Two+ tenants, RLS + `FORCE ROW LEVEL SECURITY`, isolation tests green, CI pass |
| Sprint 2 — Ingestion and Retrieval | T6–T12 | IN_PROGRESS (Code complete; live DB/Docker verification blocked in current env) | 200+ docs ingest, worker crash/restart idempotency, ACL pre-filtered retrieval |
| Sprint 3 — RAG and Query Pipeline | T13–T16 | DONE (Unit/API verified; live Redis/DB integration blocked on Docker) | Reranker, grounded Q&A + citations + injection defense + abstention, SSE `/v1/ask`, Redis query cache |
| Sprint 4 — Production Readiness | T17–T21 | DONE (Unit/benchmark/eval verified; live Docker Compose E2E blocked on Docker) | Rate limiting + `/v1/usage`, Prometheus + JSON logs, load benchmark, 60-Q golden set ablation, ADRs & docs |
