# ADR-005: Ingestion Queue — Redis BRPOPLPUSH vs Celery vs Kafka

- **Context:** Document ingestion (parse -> chunk -> embed -> upsert) must be asynchronous, crash-recoverable, and idempotent without heavy operational overhead.
- **Options:** (1) Redis reliable queue (`BRPOPLPUSH` + `processing` recovery list); (2) Celery; (3) Kafka.
- **Decision:** Use Redis `BRPOPLPUSH` (`rag:jobs:ingestion` -> `rag:jobs:processing`) with startup `recover_stale_jobs()` and DB `ingestion_jobs` state machine.
- **Trade-offs:** Zero extra broker/worker framework dependencies and deterministic crash recovery; can migrate to Celery/Kafka if multi-stage fan-out is needed later.
