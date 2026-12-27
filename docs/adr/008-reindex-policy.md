# ADR-008: Re-Index Policy on Embedding Model or Chunking Change

- **Context:** Changing the embedding model or chunking strategy invalidates existing vector representations in `chunks`.
- **Options:** (1) In-place overwrite; (2) Versioned re-ingestion with shadow column/table swap.
- **Decision:** `documents.version` + `chunks(document_id, version, chunk_index)` enables incremental versioned re-indexing; for model dimension changes, create a new Alembic migration, backfill asynchronously per tenant, and atomically swap.
- **Trade-offs:** Requires temporary storage overhead during backfill, but avoids search downtime or mixed-embedding corruption.
