import numpy as np
import pytest

from actwise.retrieval.stores import NumpyStore
from tests.unit.toys import PASSAGES, CountingEmbedder

PAYLOADS = [p.payload for p in PASSAGES]
VECTORS = CountingEmbedder().encode([p.text for p in PASSAGES])


def test_numpy_store_returns_best_matches_first():
    """Search returns the `k` most similar keys with their scores, best first."""
    store = NumpyStore([{"key": "a"}, {"key": "b"}, {"key": "c"}], np.eye(3, dtype=np.float32))

    assert store.search(np.array([0.1, 0.9, 0.0]), k=2) == [
        ("b", pytest.approx(0.9)),
        ("a", pytest.approx(0.1)),
    ]


def test_numpy_store_round_trips_through_a_file(tmp_path):
    """`load()` gives back the payloads and vectors that `save()` wrote."""
    NumpyStore(PAYLOADS, VECTORS).save(tmp_path / "index.npz")

    store = NumpyStore.load(tmp_path / "index.npz")

    assert store.payloads == PAYLOADS
    assert np.array_equal(store.vectors, VECTORS)


def test_numpy_store_needs_one_payload_per_vector():
    """A store with fewer payloads than vectors is refused."""
    with pytest.raises(ValueError):
        NumpyStore([{"key": "a"}], np.eye(2, dtype=np.float32))


def test_numpy_store_where_keeps_matching_payloads():
    """`where` drops every passage whose payload differs."""
    store = NumpyStore(PAYLOADS, VECTORS)

    keys = [key for key, _ in store.search(VECTORS[0], k=5, where={"law": "gdpr"})]

    assert keys == ["GDPR-Art17-1@en", "GDPR-Art83-5@en"]
