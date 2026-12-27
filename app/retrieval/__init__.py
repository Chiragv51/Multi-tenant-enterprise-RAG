"""app/retrieval — Document retrieval and search package."""

from app.retrieval.service import (
    RetrievalService,
    build_document_acl_filter,
    get_chunk_by_id,
    get_document_chunks,
    get_visible_documents,
    search_chunks,
    search_chunks_hybrid,
    search_chunks_text,
)

__all__ = [
    "RetrievalService",
    "build_document_acl_filter",
    "get_chunk_by_id",
    "get_document_chunks",
    "get_visible_documents",
    "search_chunks",
    "search_chunks_hybrid",
    "search_chunks_text",
]
