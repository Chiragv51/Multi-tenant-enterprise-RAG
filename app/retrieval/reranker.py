"""app/retrieval/reranker.py — Cross-encoder and fallback reranking (T13).

Supports:
- CrossEncoderReranker: Uses sentence-transformers CrossEncoder (e.g., BAAI/bge-reranker-base)
  when enabled and available.
- LexicalFallbackReranker: Deterministic token-overlap + RRF score blend used when
  cross-encoder model is disabled or unavailable (e.g., offline CI/tests).
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from app.core.config import get_settings

if TYPE_CHECKING:
    from app.schemas.retrieval import ChunkSearchResult

logger = logging.getLogger("retrieval.reranker")
settings = get_settings()

_WORD_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


class BaseReranker(ABC):
    """Abstract interface for result reranking."""

    @abstractmethod
    def rerank(
        self,
        query: str,
        candidates: list[ChunkSearchResult],
        top_k: int = 5,
    ) -> list[ChunkSearchResult]:
        """Rerank candidate chunks for the given query and return top_k."""


class LexicalFallbackReranker(BaseReranker):
    """Deterministic lexical-overlap + base-similarity reranker."""

    def rerank(
        self,
        query: str,
        candidates: list[ChunkSearchResult],
        top_k: int = 5,
    ) -> list[ChunkSearchResult]:
        if not candidates:
            return []

        q_tokens = _tokenize(query)
        scored: list[tuple[float, ChunkSearchResult]] = []

        for cand in candidates:
            c_tokens = _tokenize(cand.content)
            overlap = (
                len(q_tokens & c_tokens) / max(len(q_tokens), 1) if q_tokens else 0.0
            )
            # Blend base retrieval score (normalized) with lexical overlap
            blended = round((0.6 * float(cand.similarity)) + (0.4 * overlap), 5)
            item = cand.model_copy(update={"similarity": blended})
            scored.append((blended, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:top_k]]


class CrossEncoderReranker(BaseReranker):
    """Cross-encoder reranker backed by sentence-transformers with safe fallback."""

    def __init__(self, model_name: str = "BAAI/bge-reranker-base") -> None:
        self.model_name = model_name
        self._model = None
        self._load_failed = False
        self._fallback = LexicalFallbackReranker()

    def _get_model(self):
        if self._model is not None:
            return self._model
        if self._load_failed:
            return None
        try:
            from sentence_transformers import CrossEncoder

            self._model = CrossEncoder(self.model_name, device="cpu")
            return self._model
        except Exception as err:
            logger.warning(
                "CrossEncoder '%s' unavailable (%s); falling back to lexical reranker.",
                self.model_name,
                err,
            )
            self._load_failed = True
            return None

    def rerank(
        self,
        query: str,
        candidates: list[ChunkSearchResult],
        top_k: int = 5,
    ) -> list[ChunkSearchResult]:
        if not candidates:
            return []

        model = self._get_model()
        if model is None:
            return self._fallback.rerank(
                query=query, candidates=candidates, top_k=top_k
            )

        pairs = [(query, cand.content) for cand in candidates]
        raw_scores = model.predict(pairs)

        scored: list[tuple[float, ChunkSearchResult]] = []
        for cand, score in zip(candidates, raw_scores, strict=True):
            val = round(float(score), 5)
            scored.append((val, cand.model_copy(update={"similarity": val})))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:top_k]]


def get_reranker() -> BaseReranker:
    """Return configured reranker instance."""
    reranker_mode = getattr(settings, "RERANKER_MODE", "lexical").lower()
    if reranker_mode == "cross_encoder":
        model_name = getattr(settings, "RERANKER_MODEL", "BAAI/bge-reranker-base")
        return CrossEncoderReranker(model_name=model_name)
    return LexicalFallbackReranker()


reranker_service: BaseReranker = get_reranker()
