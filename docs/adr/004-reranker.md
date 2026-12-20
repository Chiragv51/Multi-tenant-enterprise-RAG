# ADR-004: Reranker — Cross-Encoder vs Lexical Fallback

- **Context:** Bi-encoder retrieval + RRF returns top-20 candidates, but top-5 precision benefits from query-document cross-attention.
- **Options:** (1) No reranker; (2) Always-on `bge-reranker-base`; (3) Configurable `CrossEncoderReranker` (`BAAI/bge-reranker-base`) with `LexicalFallbackReranker` when offline/disabled.
- **Decision:** Support `CrossEncoderReranker` behind `BaseReranker` with automatic fallback to `LexicalFallbackReranker` when CPU/offline constraints apply.
- **Trade-offs:** Cross-encoder adds ~150-400ms on CPU; configurable mode allows trading latency for precision and guarantees deterministic offline CI execution.
