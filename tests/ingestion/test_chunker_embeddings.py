"""tests/ingestion/test_chunker_embeddings.py — Unit tests for chunker and embeddings (T8).

Verifies:
- DocumentChunker:
  - Page-aware chunking preserving page numbers and section headers.
  - Configurable chunk_size and chunk_overlap.
  - Deterministic UUID5 chunk IDs.
- EmbeddingService:
  - Dimension strictly 384 (conforming to Vector(384)).
  - Unit normalization.
  - Batch embedding handling.
"""

from __future__ import annotations

import math
import uuid

from app.ingestion.chunker import DocumentChunker
from app.ingestion.embeddings import EmbeddingService
from app.ingestion.parsers.base import ParsedDocument, ParsedPage


def test_chunker_page_and_metadata_preservation():
    chunker = DocumentChunker(chunk_size=100, chunk_overlap=20)

    pages = [
        ParsedPage(
            page_number=1,
            text="First page content discussing multi-tenancy and database schemas.",
            metadata={"chapter": "1"},
        ),
        ParsedPage(
            page_number=2,
            text="Second page content detailing Row-Level Security and PostgreSQL.",
            metadata={"chapter": "2"},
        ),
    ]
    parsed_doc = ParsedDocument(
        text="\n\n".join(p.text for p in pages),
        pages=pages,
        metadata={"filename": "architecture.pdf"},
    )

    t_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    chunks = chunker.chunk_document(
        doc=parsed_doc,
        tenant_id=t_id,
        document_id=doc_id,
        version=1,
        document_title="Architecture Spec",
    )

    assert len(chunks) >= 2
    # Check page preservation
    page_numbers = {c.page for c in chunks}
    assert 1 in page_numbers
    assert 2 in page_numbers

    # Check metadata preservation
    for c in chunks:
        assert c.chunk_metadata["document_title"] == "Architecture Spec"
        assert "page" in c.chunk_metadata
        assert isinstance(c.id, uuid.UUID)


def test_chunker_deterministic_chunk_ids():
    chunker = DocumentChunker()
    pages = [ParsedPage(page_number=1, text="Deterministic text content.")]
    doc = ParsedDocument(text="Deterministic text content.", pages=pages)

    t_id = uuid.uuid4()
    doc_id = uuid.uuid4()

    run1 = chunker.chunk_document(doc, t_id, doc_id, version=1)
    run2 = chunker.chunk_document(doc, t_id, doc_id, version=1)

    assert len(run1) == len(run2)
    for c1, c2 in zip(run1, run2):
        assert c1.id == c2.id
        assert c1.content == c2.content


def test_embedding_service_dimensions_and_normalization():
    embedder = EmbeddingService(use_fallback=True)
    texts = [
        "Multi-tenant PostgreSQL with row-level security.",
        "FastAPI asynchronous ingestion pipeline.",
        "MinIO object storage integration.",
    ]

    embeddings = embedder.embed_texts(texts)
    assert len(embeddings) == 3

    for vec in embeddings:
        # Strictly 384 dimensions matching Vector(384) in schema
        assert len(vec) == 384
        # Verify unit normalization: sqrt(sum(x^2)) ~= 1.0
        norm = math.sqrt(sum(x * x for x in vec))
        assert abs(norm - 1.0) < 1e-3


def test_embedding_service_single_and_empty():
    embedder = EmbeddingService(use_fallback=True)
    single_vec = embedder.embed_single("Test query")
    assert len(single_vec) == 384

    empty_res = embedder.embed_texts([])
    assert empty_res == []
