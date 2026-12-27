# ADR-007: Embedding Model — Open-Source vs Hosted API

- **Context:** Healthcare and insurance documents require strict data privacy, predictable cost, and offline testability.
- **Options:** (1) Hosted OpenAI embeddings; (2) Local open-source `BAAI/bge-small-en-v1.5` (384 dims) behind an `EmbeddingService` interface.
- **Decision:** Use local `BAAI/bge-small-en-v1.5` (384-dim) with deterministic hash-projection fallback when offline.
- **Trade-offs:** Zero per-token embedding cost and no tenant document text leaves the VPC; 384 dims keeps pgvector index memory compact.
