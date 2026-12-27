"""app/ingestion/embeddings.py — Vector Embedding Generation Service (T8).

Provides batch embedding generation for 384-dimensional dense vectors.
Matches the pgvector column `embedding Vector(384)` for BAAI/bge-small-en-v1.5.
Supports deterministic fallback generation for lightning-fast, offline testing.
"""

from __future__ import annotations

import hashlib
import logging
import os
from typing import Any

import numpy as np

from app.core.config import get_settings

logger = logging.getLogger("ingestion.embeddings")
settings = get_settings()

DEFAULT_DIMENSION = 384


class EmbeddingService:
    """Batch vector embedding generator with caching and deterministic fallback."""

    def __init__(
        self,
        model_name: str | None = None,
        dimension: int = DEFAULT_DIMENSION,
        use_fallback: bool | None = None,
    ) -> None:
        self.model_name = model_name or settings.DEFAULT_EMBEDDING_MODEL
        self.dimension = dimension
        self._model: Any | None = None
        self._fallback_mode = (
            use_fallback
            if use_fallback is not None
            else os.environ.get("USE_FALLBACK_EMBEDDINGS", "false").lower()
            in ("true", "1")
        )

    def _get_model(self) -> Any | None:
        if self._fallback_mode:
            return None
        if self._model is not None:
            return self._model
        try:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name)
            logger.info("Loaded embedding model '%s'", self.model_name)
            return self._model
        except Exception as err:
            logger.warning(
                "Could not load SentenceTransformer '%s' (%s). Using deterministic generator.",
                self.model_name,
                err,
            )
            self._fallback_mode = True
            return None

    def _deterministic_vector(self, text: str) -> list[float]:
        """Generate a deterministic, unit-normalized float32 vector derived from text SHA-256."""
        h = hashlib.sha256(text.encode("utf-8")).digest()
        seed = int.from_bytes(h[:4], "little")
        rng = np.random.RandomState(seed)
        vec = rng.randn(self.dimension).astype(np.float32)
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec /= norm
        return vec.tolist()

    def embed_texts(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        """Generate normalized vector embeddings for a list of text strings in batches."""
        if not texts:
            return []

        model = self._get_model()
        if model is not None:
            try:
                embeddings = model.encode(
                    texts,
                    batch_size=batch_size,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                )
                return [arr.tolist() for arr in embeddings]
            except Exception as err:
                logger.warning("Model batch encode failed (%s). Falling back.", err)

        # Fallback deterministic batch generation
        return [self._deterministic_vector(t) for t in texts]

    def embed_text(self, text: str) -> list[float]:
        """Generate a vector embedding for a single text string."""
        return self.embed_texts([text])[0]

    def embed_single(self, text: str) -> list[float]:
        """Convenience alias for single text embedding."""
        return self.embed_text(text)


# Global singleton instance
embedding_service = EmbeddingService()
