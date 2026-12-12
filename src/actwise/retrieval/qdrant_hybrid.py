"""Stage 1 of the hybrid search in Qdrant: dense and BM25 in one collection, fused with RRF.

Each point holds a passage's dense vector (`dense`, cosine) and its BM25 term
weights (`bm25`, sparse); Qdrant's IDF modifier finishes the BM25 score. One
`query_points` call runs both searches and fuses them, with the results of
`hybrid.LocalFusion` (decision 015).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from actwise.retrieval.bm25 import BM25
from actwise.retrieval.fusion import Fused

DENSE, SPARSE = "dense", "bm25"  # the two named vectors of a point
LOCAL_URL = "http://localhost:6333"  # docker compose up -d qdrant


def point_id(key: str) -> str:
    """UUID from the storage key, so FR never overwrites EN (R1)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))


def sparse_vector(weights: dict[int, float]) -> Any:
    """Term id -> weight, as Qdrant reads it."""
    from qdrant_client import models

    return models.SparseVector(indices=list(weights), values=list(weights.values()))


@dataclass(frozen=True)
class Collection:
    """A hybrid collection, in the local Docker Qdrant or in Qdrant Cloud (step 9)."""

    name: str
    cloud: bool

    def client(self, env: Mapping[str, str], timeout: int = 5) -> Any:
        """Cloud: QDRANT_URL and QDRANT_API_KEY. Local: QDRANT_LOCAL_URL, or localhost."""
        from qdrant_client import QdrantClient

        if self.cloud:
            key = env.get("QDRANT_API_KEY") or None
            return QdrantClient(url=env["QDRANT_URL"], api_key=key, timeout=timeout)
        return QdrantClient(url=env.get("QDRANT_LOCAL_URL") or LOCAL_URL, timeout=timeout)


BGE_M3_COLLECTION = Collection("actwise_bge_m3_hybrid", cloud=False)  # system E′
INT8_COLLECTION = Collection("actwise_ft_int8_hybrid", cloud=True)  # system J′


class QdrantHybrid:
    """Dense + BM25 + RRF in one Qdrant query, as `LocalFusion` does in process."""

    def __init__(
        self,
        client: Any,
        collection: str,
        bm25: BM25,
        k_each: int = 30,
        rrf_k: int = 60,
    ):
        """Search `collection` with `client`; `bm25` holds the passages and their terms."""
        self.client, self.collection = client, collection
        self.bm25, self.k_each, self.rrf_k = bm25, k_each, rrf_k
        self.config = {
            **bm25.config,
            "fusion": {"method": "rrf", "k": rrf_k, "k_each": k_each, "in": f"qdrant:{collection}"},
        }

    def index(self, vectors: np.ndarray, batch_size: int = 256) -> None:
        """Recreate the collection with one point per passage of `bm25`.

        `vectors` has one row per passage, in their order, as `build_store` returns
        them. Starting empty means a passage gone from the corpus leaves no point,
        and the IDF counts only the current corpus.
        """
        from qdrant_client import models

        if self.client.collection_exists(self.collection):
            self.client.delete_collection(self.collection)
        self.client.create_collection(
            self.collection,
            vectors_config={
                DENSE: models.VectorParams(size=vectors.shape[1], distance=models.Distance.COSINE)
            },
            sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        documents = self.bm25.document_vectors()
        points = [
            models.PointStruct(
                id=point_id(passage.key),
                vector={DENSE: vector.tolist(), SPARSE: sparse_vector(weights)},
                payload=passage.payload,  # key, id, law, lang: readable in the Qdrant dashboard
            )
            for passage, vector, weights in zip(self.bm25.passages, vectors, documents, strict=True)
        ]
        for start in range(0, len(points), batch_size):
            self.client.upsert(self.collection, points=points[start : start + batch_size])

    def sparse(self, query: str) -> Any:
        """The BM25 query vector: the count of each known term."""
        return sparse_vector(self.bm25.query_vector(query))

    def fused(self, query: str, vector: np.ndarray) -> Fused:
        """The best `k_each` of each vector, fused with RRF by Qdrant, in one round trip.

        Qdrant orders tied scores differently from call to call. In process, `rrf` keeps
        ties in dense order, then the passages BM25 alone found (two of those never tie),
        so the same call also returns the dense ranking, to sort ties the same way.
        """
        from qdrant_client import models

        exact = models.SearchParams(exact=True)  # as NumPy: no approximate HNSW
        dense = vector.tolist()
        prefetch = [models.Prefetch(query=dense, using=DENSE, limit=self.k_each, params=exact)]
        if (sparse := self.sparse(query)).indices:  # no known term: BM25 finds nothing
            prefetch.append(models.Prefetch(query=sparse, using=SPARSE, limit=self.k_each))
        fused, ranking = self.client.query_batch_points(
            self.collection,
            requests=[
                models.QueryRequest(
                    prefetch=prefetch,
                    query=models.RrfQuery(rrf=models.Rrf(k=self.rrf_k + 1)),  # ranks from 0
                    limit=2 * self.k_each,
                    with_payload=["key"],
                ),
                models.QueryRequest(
                    query=dense, using=DENSE, limit=self.k_each, params=exact, with_payload=["key"]
                ),
            ],
        )
        rank = {point.payload["key"]: i for i, point in enumerate(ranking.points)}
        scored = [(point.payload["key"], point.score) for point in fused.points]
        return sorted(scored, key=lambda item: (-item[1], rank.get(item[0], self.k_each)))
