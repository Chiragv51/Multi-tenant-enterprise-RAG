# ADR-003: Hybrid Search Fusion — RRF vs Weighted Score

- **Context:** Dense embeddings capture semantic similarity while PostgreSQL `tsvector` BM25/GIN captures exact policy IDs, drug names, and acronyms.
- **Options:** (1) Raw score linear combination; (2) Reciprocal Rank Fusion (RRF, `k=60`).
- **Decision:** Use RRF (`1 / (60 + rank)`) across ACL-pre-filtered vector top-N and full-text top-N candidates.
- **Trade-offs:** Cosine similarity and `ts_rank` have incompatible scales; RRF requires no per-corpus score calibration and performs robustly across diverse tenant documents.
