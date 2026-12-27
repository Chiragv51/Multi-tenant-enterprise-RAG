"""app/ingestion — Sprint 2 Ingestion Pipeline Package (T6–T10).

Provides end-to-end multi-tenant document ingestion:
- Storage: Tenant-scoped MinIO storage service.
- Parsers: Extensible parser factory (PDF, DOCX, Markdown, HTML).
- Chunker: Page-aware structural document chunker.
- Embeddings: 384-dimensional dense vector generator.
- Pipeline: Complete orchestration, versioning, idempotency, and error handling.
- Queue: Asynchronous background dispatch and worker processing.
"""

from app.ingestion.chunker import DocumentChunker
from app.ingestion.embeddings import EmbeddingService, embedding_service
from app.ingestion.parsers import get_parser
from app.ingestion.pipeline import IngestionPipeline, ingestion_pipeline
from app.ingestion.queue import IngestionQueue, ingestion_queue
from app.ingestion.storage import StorageService, storage_service

__all__ = [
    "DocumentChunker",
    "EmbeddingService",
    "IngestionPipeline",
    "IngestionQueue",
    "StorageService",
    "embedding_service",
    "get_parser",
    "ingestion_pipeline",
    "ingestion_queue",
    "storage_service",
]
