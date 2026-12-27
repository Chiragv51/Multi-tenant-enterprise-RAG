# ADR-001: Vector Store — PostgreSQL pgvector vs Qdrant

- **Context:** Multi-tenant enterprise RAG requires vector similarity search combined with strict tenant isolation (RLS), metadata filters, and per-document ACLs.
- **Options:** (1) PostgreSQL + `pgvector`; (2) Dedicated vector DB (Qdrant / Pinecone).
- **Decision:** Use PostgreSQL 16 + `pgvector` (`vector(384)`) with `FORCE ROW LEVEL SECURITY` and SQL `EXISTS` ACL pre-filtering.
- **Trade-offs:** Eliminates dual-write consistency bugs and keeps ACL + RLS + vector search in one ACID transaction. At 10x+ scale (>10M chunks), Qdrant or read replicas can be introduced behind `RetrievalService`.
