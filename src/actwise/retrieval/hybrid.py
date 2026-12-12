"""Dense + BM25 retrieval fused with RRF, optionally reranked by a cross-encoder.

Stage 1 (search both, fuse) runs in Qdrant (`qdrant_hybrid.QdrantHybrid`) or in
process (`LocalFusion`), with the same results (decision 015). The query is
embedded once, here, and stage 2 (binding text first, then the reranker) always
runs here.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

import numpy as np

from actwise.ids import is_recital
from actwise.retrieval.bm25 import BM25
from actwise.retrieval.embedders import Embedder
from actwise.retrieval.fusion import Fused, rrf
from actwise.retrieval.passages import Hit, Passage, to_hit
from actwise.retrieval.rerank import Reranker
from actwise.retrieval.stores import Store

log = logging.getLogger(__name__)


class Fusion(Protocol):
    """Stage 1: the dense and BM25 rankings of a query, fused with RRF."""

    config: dict[str, Any]

    def fused(self, query: str, vector: np.ndarray) -> Fused:
        """(key, score) pairs, best first; `vector` is the embedded query."""
        ...


class LocalFusion:
    """Stage 1 in process: NumPy cosine, our BM25 and our RRF."""

    def __init__(self, store: Store, bm25: BM25, k_each: int = 30, rrf_k: int = 60):
        """Take `k_each` hits from each retriever."""
        self.store, self.bm25, self.k_each, self.rrf_k = store, bm25, k_each, rrf_k
        self.config = {**bm25.config, "fusion": {"method": "rrf", "k": rrf_k, "k_each": k_each}}

    def fused(self, query: str, vector: np.ndarray) -> Fused:
        """Both rankings, fused with RRF."""
        dense = [key for key, _ in self.store.search(vector, self.k_each)]
        sparse = [hit.key for hit in self.bm25.search(query, self.k_each)]
        return rrf([dense, sparse], self.rrf_k)


class FallbackFusion:
    """The primary stage 1, or the fallback when the primary fails; each failure is logged."""

    def __init__(self, primary: Fusion, fallback: Fusion):
        """Usually Qdrant first, then `LocalFusion` over the same vectors."""
        self.primary, self.fallback = primary, fallback
        self.config = primary.config | {"fallback": "in process"}

    def fused(self, query: str, vector: np.ndarray) -> Fused:
        """Ask the primary; on any error, log it and ask the fallback."""
        try:
            return self.primary.fused(query, vector)
        except Exception as exc:  # network and client errors differ per client
            log.warning("stage 1 failed, fusing in process: %r", exc)
            return self.fallback.fused(query, vector)


class HybridRetriever:
    """Stage 1 fuses the dense and BM25 rankings; stage 2 optionally reranks the top."""

    def __init__(
        self,
        embedder: Embedder,
        fusion: Fusion,
        passages: list[Passage],
        reranker: Reranker | None = None,
        rerank_pool: int = 20,
        binding_first: bool = False,
    ):
        """`passages` are those `fusion` searches; a reranker reorders the best `rerank_pool`.

        With `binding_first`, articles and annexes come before recitals, which explain
        the law in the words of a question but do not bind (docs/failure_cases.md).
        """
        self.embedder, self.fusion, self.reranker = embedder, fusion, reranker
        self.passages = {p.key: p for p in passages}
        self.rerank_pool, self.binding_first = rerank_pool, binding_first
        self.config = {
            "embedder": embedder.config,
            **fusion.config,
            "reranker": reranker.config if reranker else None,
            "rerank_pool": rerank_pool if reranker else None,
            "binding_first": binding_first,
        }

    def fused(self, query: str) -> Fused:
        """Stage 1, with binding text first if asked."""
        fused = self.fusion.fused(query, self.embedder.encode([query], kind="query")[0])
        if self.binding_first:  # stable sort: each group keeps its fused order
            fused.sort(key=lambda item: is_recital(self.passages[item[0]].id))
        return fused

    def reranked(self, query: str, fused: Fused) -> Fused:
        """Stage 2: the best `rerank_pool` reordered by the reranker, then the rest unchanged."""
        if self.reranker is None:
            return fused
        keys = [key for key, _ in fused[: self.rerank_pool]]
        scores = self.reranker.score(query, [self.passages[key].text for key in keys])
        reranked = sorted(zip(keys, scores, strict=True), key=lambda item: -item[1])
        return reranked + fused[self.rerank_pool :]

    def search(self, query: str, top_k: int = 5) -> list[Hit]:
        """The `top_k` best passages: both stages, one after the other."""
        ranked = self.reranked(query, self.fused(query))
        return [to_hit(self.passages[key], score) for key, score in ranked[:top_k]]
