# Project Roadmap — Multi-Tenant Enterprise Knowledge Search (RAG) Platform

**Repository:** `Chiragv51/Multi-tenant-enterprise-RAG`

## Milestones

| Milestone | Scope | Status | Target Exit Criteria |
| --- | --- | --- | --- |
| Sprint 1 — Security and Tenant Foundation | T1–T5 | DONE | Two+ tenants, RLS + `FORCE ROW LEVEL SECURITY`, isolation tests green, CI pass |
| Sprint 2 — Ingestion and Retrieval | T6–T12 | DONE | 202 docs ingested (0 duplicates), 4-stage worker crash/restart recovery PASS, ACL pre-filtered retrieval PASS |
| Sprint 3 — RAG and Query Pipeline | T13–T16 | DONE (Fallback LLM) | Reranker, grounded Q&A + citations + abstention, SSE `/v1/ask`, Redis query cache & tenant isolation PASS (external LLM API key not configured) |
| Sprint 4 — Production Readiness | T17–T21 | DONE | Redis rate limiting + `/v1/usage`, Prometheus `/metrics` + JSON logs, load benchmark, 60-Q golden set ablation, ADRs & docs |
