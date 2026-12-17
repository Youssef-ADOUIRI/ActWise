"""The retrieval systems of docs/ablations.md, by name: the evals and the API build them here.

Row K, the LlamaIndex version of H (step 10), lives in frameworks/ and is added by
evals/run_eval.py, so the product package never imports a framework.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from actwise.retrieval.bm25 import BM25
from actwise.retrieval.dense import CACHE_DIR, DenseRetriever, build_store
from actwise.retrieval.embedders import (
    BGE_M3,
    MINILM,
    MINILM_HUB,
    MINILM_MAX_LEN,
    Embedder,
    OnnxEmbedder,
    SentenceTransformerEmbedder,
    hub_snapshot,
)
from actwise.retrieval.hybrid import FallbackFusion, Fusion, HybridRetriever, LocalFusion
from actwise.retrieval.naive import MAX_WORDS, OVERLAP, naive_passages
from actwise.retrieval.passages import Hit, Passage, chunk_passages
from actwise.retrieval.qdrant_hybrid import (
    BGE_M3_COLLECTION,
    INT8_COLLECTION,
    Collection,
    QdrantHybrid,
)
from actwise.retrieval.rerank import BGE_RERANKER, CrossEncoderReranker

# What the API and the classifier search with, by PROFILE: E′ on the laptop, J′ on Cloud Run
PROFILES = {"local": "hybrid-binding-qdrant", "cloud": "hybrid-binding-int8-qdrant"}
MINILM_FT = "models/minilm-ft"  # evals/train_embedder.py writes it (decision 011)
MINILM_FT_INT8 = f"{MINILM_FT}-int8"  # evals/export_onnx.py writes it; MINILM_HUB is its copy


class Retriever(Protocol):
    config: dict[str, Any]

    def search(self, query: str, top_k: int = 5) -> list[Hit]:
        """The `top_k` best passages for the query, best first."""
        ...


def served_system(profile: str) -> str:
    """The system a PROFILE serves; an unknown profile is refused, naming the valid ones."""
    if profile not in PROFILES:
        raise ValueError(f"PROFILE={profile} is unknown: use one of {', '.join(PROFILES)}")
    return PROFILES[profile]


def bge_m3() -> SentenceTransformerEmbedder:
    """The pinned BGE-M3: the default embedder."""
    return SentenceTransformerEmbedder(*BGE_M3)


def dense(passages: list[Passage], embedder: Embedder | None = None) -> DenseRetriever:
    """Cosine search over cached passage vectors, with BGE-M3 by default."""
    embedder = embedder or bge_m3()
    return DenseRetriever(passages, embedder, build_store(passages, embedder, CACHE_DIR))


def hybrid(
    rerank: bool = False,
    binding_first: bool = False,
    embedder: Embedder | None = None,
    qdrant: Collection | None = None,
) -> HybridRetriever:
    """Dense and BM25 over the structure-aware chunks, fused with RRF.

    With `qdrant`, stage 1 runs in that collection, and in process when Qdrant fails.
    """
    passages, embedder = chunk_passages(), embedder or bge_m3()
    reranker = CrossEncoderReranker(*BGE_RERANKER) if rerank else None
    bm25 = BM25(passages)
    local = LocalFusion(build_store(passages, embedder, CACHE_DIR), bm25)
    fusion: Fusion = local
    if qdrant is not None:  # .env is loaded by then: run_eval.py and api/app.py load it first
        client = qdrant.client(os.environ)
        primary = QdrantHybrid(client, qdrant.name, bm25, local.k_each, local.rrf_k)
        fusion = FallbackFusion(primary, local)
    return HybridRetriever(embedder, fusion, passages, reranker, binding_first=binding_first)


def minilm(path: str | None = None) -> SentenceTransformerEmbedder:
    """The pinned base MiniLM, or the fine-tuned copy in the local folder `path`."""
    name, revision = (path, None) if path else MINILM
    return SentenceTransformerEmbedder(name, revision, max_len=MINILM_MAX_LEN, batch_size=32)


def minilm_int8() -> OnnxEmbedder:
    """The published int8 MiniLM at its pinned Hub commit: no torch, no local training."""
    return OnnxEmbedder(hub_snapshot(*MINILM_HUB))


@dataclass(frozen=True)
class System:
    description: str
    build: Callable[[], Retriever]


CHUNKS = "structure-aware chunks with their headers"
SYSTEMS = {
    "baseline": System(
        f"Baseline: fixed {MAX_WORDS}-word windows ({OVERLAP} shared) ignoring "
        "structure, dense BGE-M3, cosine similarity, no rerank",
        lambda: dense(naive_passages()),
    ),
    "dense": System(f"A: {CHUNKS}, dense BGE-M3, no rerank", lambda: dense(chunk_passages())),
    "bm25": System(f"B: {CHUNKS}, BM25 only, no rerank", lambda: BM25(chunk_passages())),
    "hybrid": System(f"C: {CHUNKS}, dense BGE-M3 + BM25 fused with RRF, no rerank", hybrid),
    "hybrid-rerank": System(
        f"D: {CHUNKS}, dense BGE-M3 + BM25 fused with RRF, top 20 reranked by bge-reranker-v2-m3",
        lambda: hybrid(rerank=True),
    ),
    "hybrid-binding": System(
        "E: as C, with articles and annexes ranked before recitals",
        lambda: hybrid(binding_first=True),
    ),
    "hybrid-rerank-binding": System(
        "F: as D, with articles and annexes ranked before recitals",
        lambda: hybrid(rerank=True, binding_first=True),
    ),
    "minilm": System(
        f"G: {CHUNKS}, dense multilingual MiniLM-L12 (base), no rerank",
        lambda: dense(chunk_passages(), minilm()),
    ),
    "minilm-ft": System(
        "H: as G, fine-tuned on questions written from train paragraphs",
        lambda: dense(chunk_passages(), minilm(MINILM_FT)),
    ),
    "minilm-ft-int8": System(
        "I: as H, exported to ONNX and quantized to int8 (no torch)",
        lambda: dense(chunk_passages(), minilm_int8()),
    ),
    "hybrid-binding-int8": System(
        "J: as E, with the int8 MiniLM of I instead of BGE-M3",
        lambda: hybrid(binding_first=True, embedder=minilm_int8()),
    ),
    "hybrid-binding-qdrant": System(
        "E′: as E, stage 1 in the local Qdrant (in process if it fails)",
        lambda: hybrid(binding_first=True, qdrant=BGE_M3_COLLECTION),
    ),
    "hybrid-binding-int8-qdrant": System(
        "J′: as J, stage 1 in Qdrant Cloud (in process if it fails)",
        lambda: hybrid(binding_first=True, embedder=minilm_int8(), qdrant=INT8_COLLECTION),
    ),
}
