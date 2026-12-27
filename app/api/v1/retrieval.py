"""app/api/v1/retrieval.py — Retrieval and vector search endpoints (T12)."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_authenticated_user
from app.core.rate_limit import enforce_rate_limit
from app.core.tenant import TenantContext
from app.db.session import get_current_tenant_db
from app.retrieval.service import RetrievalService
from app.schemas.retrieval import ChunkSearchResult, SearchRequest, SearchResponse

logger = logging.getLogger("api.retrieval")

router = APIRouter(prefix="", tags=["Retrieval"])


@router.post(
    "/retrieval/search",
    response_model=SearchResponse,
    status_code=status.HTTP_200_OK,
)
@router.post(
    "/search",
    response_model=SearchResponse,
    status_code=status.HTTP_200_OK,
)
async def search_endpoint(
    req: SearchRequest,
    ctx: TenantContext = Depends(enforce_rate_limit),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> SearchResponse:
    """Execute ACL-enforced vector, full-text, or hybrid search.

    Pre-filters candidate chunks against document_acl before ranking.
    Unauthorized chunks cannot consume top-k slots.
    Tenant admins do not bypass content access controls.
    """
    mode = req.mode.lower().strip()
    if mode == "vector":
        results = await RetrievalService.search_chunks(
            session=session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            query_text=req.query,
            top_k=req.top_k,
            document_ids=req.document_ids,
            similarity_threshold=req.similarity_threshold,
        )
    elif mode == "text":
        results = await RetrievalService.search_chunks_text(
            session=session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            query_text=req.query,
            top_k=req.top_k,
            document_ids=req.document_ids,
        )
    elif mode == "hybrid":
        results = await RetrievalService.search_chunks_hybrid(
            session=session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            query_text=req.query,
            top_k=req.top_k,
            document_ids=req.document_ids,
            rerank=req.rerank,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported search mode '{req.mode}'. Allowed modes: vector, text, hybrid.",
        )

    return SearchResponse(
        results=results,
        total=len(results),
        query=req.query,
    )


@router.get(
    "/retrieval/documents/{document_id}/chunks",
    response_model=list[ChunkSearchResult],
    status_code=status.HTTP_200_OK,
)
async def get_document_chunks_endpoint(
    document_id: uuid.UUID,
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> list[ChunkSearchResult]:
    """Retrieve all chunks belonging to a document if accessible by user under ACL."""
    chunks = await RetrievalService.get_document_chunks(
        session=session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        document_id=document_id,
    )
    if not chunks:
        # Fail closed: if document doesn't exist or user lacks ACL permission, return 404
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found or access denied.",
        )

    return [
        ChunkSearchResult(
            chunk_id=c.id,
            document_id=c.document_id,
            content=c.content,
            page=c.page,
            chunk_index=c.chunk_index,
            similarity=1.0,
            metadata=c.chunk_metadata or {},
        )
        for c in chunks
    ]


@router.get(
    "/retrieval/chunks/{chunk_id}",
    response_model=ChunkSearchResult,
    status_code=status.HTTP_200_OK,
)
async def get_chunk_endpoint(
    chunk_id: uuid.UUID,
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> ChunkSearchResult:
    """Retrieve a specific chunk if accessible by user under ACL."""
    chunk = await RetrievalService.get_chunk_by_id(
        session=session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        chunk_id=chunk_id,
    )
    if not chunk:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Chunk not found or access denied.",
        )

    return ChunkSearchResult(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        content=chunk.content,
        page=chunk.page,
        chunk_index=chunk.chunk_index,
        similarity=1.0,
        metadata=chunk.chunk_metadata or {},
    )
