"""app/schemas/ask.py — Schemas for RAG Q&A and SSE streaming (T14, T15)."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(
        ..., min_length=1, max_length=4000, description="User question"
    )
    top_k: int = Field(
        default=5, ge=1, le=20, description="Number of chunks for context"
    )
    document_ids: list[uuid.UUID] | None = Field(
        default=None, description="Optional document ID filter"
    )
    stream: bool = Field(
        default=True, description="Whether to stream SSE events or return JSON"
    )
    rerank: bool = Field(default=True, description="Whether to rerank retrieved chunks")


class Citation(BaseModel):
    document_id: str
    title: str
    page: int | None = None
    chunk_id: str


class TokenUsage(BaseModel):
    in_tokens: int = Field(default=0, alias="in")
    out_tokens: int = Field(default=0, alias="out")

    model_config = {"populate_by_name": True}


class AskResponse(BaseModel):
    answer: str | None = None
    reason: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    request_id: str
    latency_ms: int
    tokens: TokenUsage = Field(default_factory=TokenUsage)
    cached: bool = False
