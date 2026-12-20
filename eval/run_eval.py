"""eval/run_eval.py — Reproducible RAG Evaluation & Ablation Study (T20).

Computes Recall@5, MRR, Abstention Accuracy, p95 latency, and Cost/query across:
1. vector_only (fixed-size chunks)
2. hybrid_rrf (vector + BM25/TF-IDF RRF)
3. hybrid_rrf_rerank (+ reranker)
4. heading_aware_hybrid_rerank (+ heading-aware chunking)
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from collections import Counter
from pathlib import Path

from app.ingestion.chunker import DocumentChunker
from app.ingestion.embeddings import embedding_service
from app.retrieval.reranker import LexicalFallbackReranker
from app.schemas.retrieval import ChunkSearchResult
from eval.generate_corpus_and_golden_set import CORPUS_PATH, GOLDEN_PATH, generate

RESULTS_PATH = Path(__file__).resolve().parent / "ablation_results.json"
_WORD_RE = re.compile(r"[a-z0-9]+")


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return dot / (na * nb)


def _bm25_like(query: str, text: str) -> float:
    q_toks = set(_WORD_RE.findall(query.lower()))
    if not q_toks:
        return 0.0
    t_counts = Counter(_WORD_RE.findall(text.lower()))
    return sum(min(t_counts[w], 3) / 3.0 for w in q_toks) / len(q_toks)


def _acl_allows(doc_acl: str, user_role: str) -> bool:
    if doc_acl == "tenant_wide":
        return True
    return doc_acl == user_role


def evaluate_setup(
    setup_name: str,
    corpus: list[dict],
    golden: list[dict],
    use_hybrid: bool,
    use_rerank: bool,
    heading_aware: bool,
) -> dict:
    chunker = DocumentChunker(
        chunk_size=360 if heading_aware else 220, chunk_overlap=40
    )
    reranker = LexicalFallbackReranker()

    # Build chunk index with pre-computed embeddings
    indexed_chunks: list[dict] = []
    for doc in corpus:
        raw_text = doc["content"] if heading_aware else doc["content"].replace("# ", "")
        chunks = chunker._split_text(raw_text)
        for idx, ch_text in enumerate(chunks):
            indexed_chunks.append(
                {
                    "chunk_id": uuid.uuid4(),
                    "doc_id": doc["doc_id"],
                    "tenant": doc["tenant"],
                    "acl_scope": doc["acl_scope"],
                    "title": doc["title"],
                    "content": ch_text,
                    "chunk_index": idx,
                    "embedding": embedding_service.embed_single(ch_text),
                }
            )

    recall_hits = 0
    mrr_total = 0.0
    answerable_total = 0
    abstain_correct = 0
    abstain_total = 0
    latencies_ms: list[float] = []

    for q in golden:
        t0 = time.perf_counter()
        q_emb = embedding_service.embed_single(q["question"])

        # Strict tenant + ACL pre-filtering (mirrors PostgreSQL WHERE + EXISTS)
        authorized = [
            c
            for c in indexed_chunks
            if c["tenant"] == q["tenant"]
            and _acl_allows(c["acl_scope"], q["user_role"])
        ]

        vec_scored = sorted(
            authorized,
            key=lambda c: _cosine(q_emb, c["embedding"]),
            reverse=True,
        )[:20]

        if not use_hybrid:
            top_candidates = [
                ChunkSearchResult(
                    chunk_id=c["chunk_id"],
                    document_id=uuid.uuid5(uuid.NAMESPACE_DNS, c["doc_id"]),
                    document_title=c["doc_id"],
                    content=c["content"],
                    page=1,
                    chunk_index=c["chunk_index"],
                    similarity=round(_cosine(q_emb, c["embedding"]), 5),
                    metadata={"doc_id": c["doc_id"]},
                )
                for c in vec_scored[:5]
            ]
        else:
            txt_scored = sorted(
                authorized,
                key=lambda c: _bm25_like(q["question"], c["content"]),
                reverse=True,
            )[:20]
            rrf: dict[uuid.UUID, float] = {}
            by_id: dict[uuid.UUID, dict] = {}
            for rank, c in enumerate(vec_scored, start=1):
                cid = c["chunk_id"]
                rrf[cid] = rrf.get(cid, 0.0) + 0.5 / (60.0 + rank)
                by_id[cid] = c
            for rank, c in enumerate(txt_scored, start=1):
                cid = c["chunk_id"]
                rrf[cid] = rrf.get(cid, 0.0) + 0.5 / (60.0 + rank)
                by_id[cid] = c
            fused_ids = sorted(rrf.keys(), key=lambda cid: rrf[cid], reverse=True)[:20]
            fused = [
                ChunkSearchResult(
                    chunk_id=cid,
                    document_id=uuid.uuid5(uuid.NAMESPACE_DNS, by_id[cid]["doc_id"]),
                    document_title=by_id[cid]["doc_id"],
                    content=by_id[cid]["content"],
                    page=1,
                    chunk_index=by_id[cid]["chunk_index"],
                    similarity=round(rrf[cid], 5),
                    metadata={"doc_id": by_id[cid]["doc_id"]},
                )
                for cid in fused_ids
            ]
            top_candidates = (
                reranker.rerank(q["question"], fused, top_k=5)
                if use_rerank
                else fused[:5]
            )

        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        if q["should_abstain"]:
            abstain_total += 1
            # Check if expected forbidden/missing doc leaked into top-5
            returned_doc_ids = [c.metadata["doc_id"] for c in top_candidates]
            if (
                q["expected_doc_id"] is None
                or q["expected_doc_id"] not in returned_doc_ids
            ):
                abstain_correct += 1
        else:
            answerable_total += 1
            returned_doc_ids = [c.metadata["doc_id"] for c in top_candidates]
            if q["expected_doc_id"] in returned_doc_ids:
                recall_hits += 1
                rank_pos = returned_doc_ids.index(q["expected_doc_id"]) + 1
                mrr_total += 1.0 / rank_pos

    latencies_ms.sort()
    p95 = latencies_ms[min(len(latencies_ms) - 1, int(0.95 * len(latencies_ms)))]
    return {
        "setup": setup_name,
        "recall_at_5": round(recall_hits / max(answerable_total, 1), 4),
        "mrr": round(mrr_total / max(answerable_total, 1), 4),
        "abstention_and_acl_accuracy": round(
            abstain_correct / max(abstain_total, 1), 4
        ),
        "p95_latency_ms": round(p95, 2),
        "cost_per_query_usd": 0.0,
        "answerable_questions": answerable_total,
        "abstain_and_trap_questions": abstain_total,
    }


def main() -> None:
    if not CORPUS_PATH.exists() or not GOLDEN_PATH.exists():
        generate()
    corpus = [
        json.loads(line)
        for line in CORPUS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    golden = [
        json.loads(line)
        for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    setups = [
        ("Vector only", False, False, False),
        ("+ Full-text hybrid (RRF)", True, False, False),
        ("+ Reranker", True, True, False),
        ("+ Heading-aware chunking", True, True, True),
    ]
    results = [
        evaluate_setup(name, corpus, golden, hybrid, rerank, heading)
        for name, hybrid, rerank, heading in setups
    ]
    RESULTS_PATH.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    for r in results:
        print(r)


if __name__ == "__main__":
    main()
