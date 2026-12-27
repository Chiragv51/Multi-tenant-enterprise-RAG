"""app/ingestion/chunker.py — Page-Aware, Metadata-Preserving Document Chunker (T8)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.ingestion.parsers.base import ParsedDocument


@dataclass
class GeneratedChunk:
    """Represents a generated text chunk ready for embedding and vector upsert."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version: int
    chunk_index: int
    content: str
    page: int | None
    chunk_metadata: dict[str, Any] = field(default_factory=dict)


class DocumentChunker:
    """Splits ParsedDocuments into configurable, metadata-preserving chunks.

    Attributes:
        chunk_size: Target character length per chunk (default 1000 characters).
        chunk_overlap: Overlapping character length between consecutive chunks (default 100).
    """

    def __init__(self, chunk_size: int = 1000, chunk_overlap: int = 100) -> None:
        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be positive, got {chunk_size}")
        if chunk_overlap < 0 or chunk_overlap >= chunk_size:
            raise ValueError(
                f"chunk_overlap must be >= 0 and < chunk_size ({chunk_size}), got {chunk_overlap}"
            )
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    @staticmethod
    def generate_stable_chunk_id(
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version: int,
        chunk_index: int,
    ) -> uuid.UUID:
        """Derive a deterministic UUID5 for a chunk based on its unique position."""
        seed = f"{tenant_id}:{document_id}:v{version}:{chunk_index}"
        return uuid.uuid5(uuid.NAMESPACE_DNS, seed)

    def _split_text(self, text: str) -> list[str]:
        """Split a string into overlapping window slices respecting sentence/paragraph breaks."""
        text = text.strip()
        if len(text) <= self.chunk_size:
            return [text] if text else []

        chunks: list[str] = []
        start = 0
        text_len = len(text)

        while start < text_len:
            end = start + self.chunk_size
            if end >= text_len:
                chunk = text[start:].strip()
                if chunk:
                    chunks.append(chunk)
                break

            # Find nearest sentence or line boundary before end to avoid cutting words
            boundary = -1
            search_window = text[start + self.chunk_size // 2 : end]
            for sep in ["\n\n", "\n", ". ", "; ", ", ", " "]:
                pos = search_window.rfind(sep)
                if pos != -1:
                    boundary = (start + self.chunk_size // 2) + pos + len(sep)
                    break

            if boundary == -1:
                boundary = end

            chunk = text[start:boundary].strip()
            if chunk:
                chunks.append(chunk)

            # Advance by step size (chunk_size - overlap)
            start = max(boundary - self.chunk_overlap, start + 1)

        return chunks

    def chunk_document(
        self,
        doc: ParsedDocument,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version: int,
        document_title: str | None = None,
    ) -> list[GeneratedChunk]:
        """Chunk a parsed document while preserving page numbers and structural metadata."""
        chunks: list[GeneratedChunk] = []
        global_index = 0

        # 1. Page-aware chunking if pages exist
        if doc.pages:
            for page in doc.pages:
                page_text = page.text.strip()
                if not page_text:
                    continue

                page_slices = self._split_text(page_text)
                for slice_text in page_slices:
                    chunk_id = self.generate_stable_chunk_id(
                        tenant_id=tenant_id,
                        document_id=document_id,
                        version=version,
                        chunk_index=global_index,
                    )
                    meta = {
                        "page": page.page_number,
                        "document_id": str(document_id),
                        "document_version": version,
                        "document_title": document_title or "",
                        "chunk_index": global_index,
                        **page.metadata,
                        **doc.metadata,
                    }
                    chunks.append(
                        GeneratedChunk(
                            id=chunk_id,
                            tenant_id=tenant_id,
                            document_id=document_id,
                            version=version,
                            chunk_index=global_index,
                            content=slice_text,
                            page=page.page_number,
                            chunk_metadata=meta,
                        )
                    )
                    global_index += 1
        else:
            # 2. Raw text chunking fallback
            full_slices = self._split_text(doc.text)
            for slice_text in full_slices:
                chunk_id = self.generate_stable_chunk_id(
                    tenant_id=tenant_id,
                    document_id=document_id,
                    version=version,
                    chunk_index=global_index,
                )
                meta = {
                    "page": None,
                    "document_id": str(document_id),
                    "document_version": version,
                    "document_title": document_title or "",
                    "chunk_index": global_index,
                    **doc.metadata,
                }
                chunks.append(
                    GeneratedChunk(
                        id=chunk_id,
                        tenant_id=tenant_id,
                        document_id=document_id,
                        version=version,
                        chunk_index=global_index,
                        content=slice_text,
                        page=None,
                        chunk_metadata=meta,
                    )
                )
                global_index += 1

        return chunks
