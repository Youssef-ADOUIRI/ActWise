import os
import uuid
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from actwise.retrieval.bm25 import BM25
from actwise.retrieval.dense import build_store, text_hash
from actwise.retrieval.embedders import l2_normalize
from actwise.retrieval.hybrid import LocalFusion
from actwise.retrieval.qdrant_hybrid import LOCAL_URL, QdrantHybrid, point_id
from tests.unit.toys import PASSAGES

qdrant_client = pytest.importorskip("qdrant_client")

QUERIES = ["right to erasure", "ban on prohibited practices", "risk management", "fine"]


class RandomEmbedder:
    """A seeded random unit vector per text: unlike the bag of words, no two passages tie."""

    config = {"model": "random", "dim": 16}

    def encode(self, texts, kind="passage"):
        """The same vector for the same text, every time."""
        rng = [np.random.default_rng(int(text_hash(text)[:8], 16)) for text in texts]
        return l2_normalize(np.array([r.standard_normal(16) for r in rng], dtype=np.float32))


@pytest.fixture(params=["memory", pytest.param("server", marks=pytest.mark.integration)])
def client(request):
    """Qdrant in process (always) and the Docker server (when one is running)."""
    if request.param == "memory":
        yield qdrant_client.QdrantClient(":memory:")
        return
    url = os.environ.get("QDRANT_LOCAL_URL") or LOCAL_URL
    try:
        httpx.get(f"{url}/readyz", timeout=2).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("no Qdrant server: run `docker compose up -d qdrant`")
    client = qdrant_client.QdrantClient(url=url)
    yield client
    client.close()


@pytest.fixture
def stage1(client, tmp_path):
    """Stage 1 over the toy passages twice: in Qdrant, and in process (3 hits each)."""
    store, bm25 = build_store(PASSAGES, RandomEmbedder(), tmp_path), BM25(PASSAGES)
    qdrant = QdrantHybrid(client, f"actwise_test_{uuid.uuid4().hex[:8]}", bm25, k_each=3)
    qdrant.index(store.vectors)
    qdrant.index(store.vectors)  # re-indexing starts empty: no extra points
    yield qdrant, LocalFusion(store, bm25, k_each=3)
    client.delete_collection(qdrant.collection)


def test_bm25_in_qdrant_scores_as_bm25(stage1):
    """Our term weights times Qdrant's IDF give each passage the score of `BM25.search()`."""
    qdrant, _ = stage1

    for query in QUERIES:
        result = qdrant.client.query_points(
            qdrant.collection, qdrant.sparse(query), using="bm25", limit=10, with_payload=True
        )
        scores = {point.payload["key"]: point.score for point in result.points}
        assert scores == pytest.approx({h.key: h.score for h in qdrant.bm25.search(query, 10)})
    assert qdrant.client.count(qdrant.collection).count == len(PASSAGES)


@pytest.mark.parametrize("query", [*QUERIES, "erasure", "prohibited", "quantum blockchain"])
def test_stage_one_in_qdrant_matches_in_process(stage1, query):
    """Same keys, same RRF scores, same order: "erasure" and "prohibited" tie a dense-only
    passage with a BM25-only one. A query with no known term is fused from dense alone.
    """
    qdrant, local = stage1
    vector = RandomEmbedder().encode([query], kind="query")[0]

    fused, expected = qdrant.fused(query, vector), local.fused(query, vector)

    assert [key for key, _ in fused] == [key for key, _ in expected]
    assert dict(fused) == pytest.approx(dict(expected))


def points(*keys, score=0.5):
    """A Qdrant response holding `keys`, in that order, all with `score`."""
    return SimpleNamespace(
        points=[
            qdrant_client.models.ScoredPoint(id=i, version=0, score=score, payload={"key": key})
            for i, key in enumerate(keys)
        ]
    )


class TiedQdrant:
    """A server that returns three tied points in no useful order."""

    def query_batch_points(self, collection, requests):
        """The fused points, then the dense ranking: b before a; s is found by BM25 alone."""
        return [points("s", "a", "b"), points("b", "a", score=0.9)]


def test_ties_come_back_in_dense_order():
    """The server orders tied scores differently from call to call; in process, ties keep
    the dense order, then come the BM25-only passages. Qdrant's results are sorted that way."""
    qdrant = QdrantHybrid(TiedQdrant(), "actwise_test", BM25(PASSAGES))

    assert qdrant.fused("risk", np.zeros(16)) == [("b", 0.5), ("a", 0.5), ("s", 0.5)]


def test_point_ids_keep_languages_apart():
    """EN and FR share a chunk id but get two points, and re-indexing reuses them (R1)."""
    en, fr = point_id("AIA-Art5-1@en"), point_id("AIA-Art5-1@fr")

    assert en != fr
    assert en == point_id("AIA-Art5-1@en")
