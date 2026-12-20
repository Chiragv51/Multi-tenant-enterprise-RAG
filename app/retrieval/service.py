"""app/retrieval/service.py — Document ACL-enforced retrieval and vector search engine (T12).

Enforces:
1. Document ACL evaluated directly in the PostgreSQL query using JOIN/EXISTS before vector ranking.
2. Supports tenant-wide, user-specific, and group-specific grants via live user_groups subquery.
3. Fail-closed: missing, empty, or unshared document_acl yields zero results.
4. Tenant admin receives no automatic content bypass (content privacy enforced per ADR-09).
5. Pre-filtering guarantees unauthorized chunks cannot consume top-k slots.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import (
    Chunk,
    Document,
    DocumentACL,
    DocumentStatus,
    PrincipalType,
    UserGroup,
)
from app.ingestion.embeddings import embedding_service
from app.retrieval.reranker import reranker_service
from app.schemas.retrieval import ChunkSearchResult

logger = logging.getLogger("retrieval.service")


def build_document_acl_filter(
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    target_doc_column: ColumnElement[uuid.UUID] = Chunk.document_id,
) -> ColumnElement[bool]:
    """Construct a SQL EXISTS expression ensuring the requesting user has permission via document_acl.

    Access is granted if:
    - principal_type = 'tenant' (tenant-wide access)
    - principal_type = 'user' AND user_id = :user_id
    - principal_type = 'group' AND group_id IN (
          SELECT group_id FROM user_groups WHERE tenant_id = :tenant_id AND user_id = :user_id
      )

    Fail-closed: If no rows exist in document_acl for this document, EXISTS evaluates to FALSE.
    Admin note: Tenant administrators do NOT bypass this filter (ADR-09 D4).
    """
    user_groups_subq = (
        select(UserGroup.group_id)
        .where(
            UserGroup.tenant_id == tenant_id,
            UserGroup.user_id == user_id,
        )
        .scalar_subquery()
    )

    acl_condition = or_(
        DocumentACL.principal_type == PrincipalType.tenant,
        (DocumentACL.principal_type == PrincipalType.user)
        & (DocumentACL.user_id == user_id),
        (DocumentACL.principal_type == PrincipalType.group)
        & DocumentACL.group_id.in_(user_groups_subq),
    )

    return (
        select(DocumentACL.id)
        .where(
            DocumentACL.tenant_id == tenant_id,
            DocumentACL.document_id == target_doc_column,
            acl_condition,
        )
        .exists()
    )


class RetrievalService:
    """Core retrieval service with kernel-level SQL ACL enforcement and multi-modal search."""

    @staticmethod
    async def search_chunks(
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        query_vector: list[float] | None = None,
        query_text: str | None = None,
        top_k: int = 5,
        document_ids: list[uuid.UUID] | None = None,
        similarity_threshold: float | None = None,
    ) -> list[ChunkSearchResult]:
        """Perform dense vector similarity search with pre-ranking ACL enforcement."""
        if query_vector is None:
            if not query_text or not query_text.strip():
                return []
            query_vector = embedding_service.embed_single(query_text)

        acl_filter = build_document_acl_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            target_doc_column=Chunk.document_id,
        )

        distance_expr = Chunk.embedding.cosine_distance(query_vector)
        similarity_expr = (1.0 - distance_expr).label("similarity")

        stmt = (
            select(
                Chunk,
                Document.title.label("document_title"),
                similarity_expr,
            )
            .join(
                Document,
                (Document.tenant_id == Chunk.tenant_id)
                & (Document.id == Chunk.document_id),
            )
            .where(
                Chunk.tenant_id == tenant_id,
                Document.status == DocumentStatus.indexed,
                acl_filter,
            )
        )

        if document_ids:
            stmt = stmt.where(Chunk.document_id.in_(document_ids))

        if similarity_threshold is not None:
            stmt = stmt.where(similarity_expr >= similarity_threshold)

        # Pre-filter in WHERE ensures unauthorized chunks do not consume top-k slots
        stmt = stmt.order_by(distance_expr.asc()).limit(top_k)

        result = await session.execute(stmt)
        rows = result.all()

        results: list[ChunkSearchResult] = []
        for chunk, doc_title, sim in rows:
            clean_sim = max(0.0, min(1.0, float(sim))) if sim is not None else 0.0
            results.append(
                ChunkSearchResult(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    document_title=doc_title,
                    content=chunk.content,
                    page=chunk.page,
                    chunk_index=chunk.chunk_index,
                    similarity=clean_sim,
                    metadata=chunk.chunk_metadata or {},
                )
            )
        return results

    @staticmethod
    async def search_chunks_text(
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        query_text: str,
        top_k: int = 5,
        document_ids: list[uuid.UUID] | None = None,
    ) -> list[ChunkSearchResult]:
        """Perform full-text keyword search (BM25/tsvector) with pre-ranking ACL enforcement."""
        if not query_text or not query_text.strip():
            return []

        acl_filter = build_document_acl_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            target_doc_column=Chunk.document_id,
        )

        tsquery = func.plainto_tsquery("english", query_text)
        rank_expr = func.ts_rank_cd(Chunk.tsv, tsquery).label("rank")

        stmt = (
            select(
                Chunk,
                Document.title.label("document_title"),
                rank_expr,
            )
            .join(
                Document,
                (Document.tenant_id == Chunk.tenant_id)
                & (Document.id == Chunk.document_id),
            )
            .where(
                Chunk.tenant_id == tenant_id,
                Document.status == DocumentStatus.indexed,
                acl_filter,
                Chunk.tsv.op("@@")(tsquery),
            )
        )

        if document_ids:
            stmt = stmt.where(Chunk.document_id.in_(document_ids))

        stmt = stmt.order_by(rank_expr.desc()).limit(top_k)

        result = await session.execute(stmt)
        rows = result.all()

        results: list[ChunkSearchResult] = []
        for chunk, doc_title, rank in rows:
            score = max(0.0, min(1.0, float(rank))) if rank is not None else 0.0
            results.append(
                ChunkSearchResult(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    document_title=doc_title,
                    content=chunk.content,
                    page=chunk.page,
                    chunk_index=chunk.chunk_index,
                    similarity=score,
                    metadata=chunk.chunk_metadata or {},
                )
            )
        return results

    @staticmethod
    async def search_chunks_hybrid(
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        query_text: str,
        query_vector: list[float] | None = None,
        top_k: int = 5,
        document_ids: list[uuid.UUID] | None = None,
        alpha: float = 0.5,
        rerank: bool = True,
    ) -> list[ChunkSearchResult]:
        """Perform hybrid retrieval combining vector similarity and full-text keyword ranking."""
        candidate_k = max(top_k * 4, 20) if rerank else top_k * 2
        vector_results = await RetrievalService.search_chunks(
            session=session,
            tenant_id=tenant_id,
            user_id=user_id,
            query_vector=query_vector,
            query_text=query_text,
            top_k=candidate_k,
            document_ids=document_ids,
        )
        text_results = await RetrievalService.search_chunks_text(
            session=session,
            tenant_id=tenant_id,
            user_id=user_id,
            query_text=query_text,
            top_k=candidate_k,
            document_ids=document_ids,
        )

        # Merge results using Reciprocal Rank Fusion (RRF)
        rrf_k = 60.0
        scores: dict[uuid.UUID, float] = {}
        items: dict[uuid.UUID, ChunkSearchResult] = {}

        for rank, res in enumerate(vector_results, start=1):
            scores[res.chunk_id] = scores.get(res.chunk_id, 0.0) + (
                alpha * (1.0 / (rrf_k + rank))
            )
            items[res.chunk_id] = res

        for rank, res in enumerate(text_results, start=1):
            scores[res.chunk_id] = scores.get(res.chunk_id, 0.0) + (
                (1.0 - alpha) * (1.0 / (rrf_k + rank))
            )
            if res.chunk_id not in items:
                items[res.chunk_id] = res

        fusion_limit = max(top_k * 4, 20) if rerank else top_k
        sorted_chunk_ids = sorted(
            scores.keys(), key=lambda cid: scores[cid], reverse=True
        )[:fusion_limit]

        fused_results: list[ChunkSearchResult] = []
        for cid in sorted_chunk_ids:
            item = items[cid]
            item.similarity = round(scores[cid], 5)
            fused_results.append(item)

        if rerank and fused_results:
            return reranker_service.rerank(
                query=query_text,
                candidates=fused_results,
                top_k=top_k,
            )

        return fused_results[:top_k]

    @staticmethod
    async def get_visible_documents(
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> list[Document]:
        """Query all documents currently accessible by the requesting user under active ACL rules."""
        acl_filter = build_document_acl_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            target_doc_column=Document.id,
        )

        stmt = (
            select(Document)
            .where(
                Document.tenant_id == tenant_id,
                Document.status == DocumentStatus.indexed,
                acl_filter,
            )
            .order_by(Document.created_at)
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def get_chunk_by_id(
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        chunk_id: uuid.UUID,
    ) -> Chunk | None:
        """Fetch a specific chunk by ID if and only if the requesting user has ACL permission."""
        acl_filter = build_document_acl_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            target_doc_column=Chunk.document_id,
        )

        stmt = (
            select(Chunk)
            .join(
                Document,
                (Document.tenant_id == Chunk.tenant_id)
                & (Document.id == Chunk.document_id),
            )
            .where(
                Chunk.tenant_id == tenant_id,
                Chunk.id == chunk_id,
                Document.status == DocumentStatus.indexed,
                acl_filter,
            )
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_document_chunks(
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> list[Chunk]:
        """Retrieve all chunks belonging to a document if accessible by user."""
        acl_filter = build_document_acl_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            target_doc_column=Chunk.document_id,
        )

        stmt = (
            select(Chunk)
            .join(
                Document,
                (Document.tenant_id == Chunk.tenant_id)
                & (Document.id == Chunk.document_id),
            )
            .where(
                Chunk.tenant_id == tenant_id,
                Chunk.document_id == document_id,
                Document.status == DocumentStatus.indexed,
                acl_filter,
            )
            .order_by(Chunk.chunk_index)
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())


# Top-level functional aliases for direct service usage
get_visible_documents = RetrievalService.get_visible_documents
search_chunks = RetrievalService.search_chunks
search_chunks_text = RetrievalService.search_chunks_text
search_chunks_hybrid = RetrievalService.search_chunks_hybrid
get_chunk_by_id = RetrievalService.get_chunk_by_id
get_document_chunks = RetrievalService.get_document_chunks
