"""app/schemas/retrieval.py — Schemas for search and retrieval (T12)."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Search query string")
    top_k: int = Field(default=5, ge=1, le=100, description="Maximum chunks to return")
    mode: str = Field(
        default="vector",
        description="Search mode: 'vector', 'text', or 'hybrid'",
    )
    document_ids: list[uuid.UUID] | None = Field(
        default=None, description="Optional document ID filter"
    )
    similarity_threshold: float | None = Field(
        default=None, description="Minimum similarity score filter"
    )
    rerank: bool = Field(
        default=True,
        description="Whether to apply reranking to hybrid search results (T13)",
    )


class ChunkSearchResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str | None = None
    content: str
    page: int | None = None
    chunk_index: int
    similarity: float = Field(..., description="Cosine similarity score (0.0 to 1.0)")
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(BaseModel):
    results: list[ChunkSearchResult]
    total: int
    query: str
