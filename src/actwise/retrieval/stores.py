"""Vector stores behind one `search()`: NumPy, exact and in process.

Qdrant runs the whole of stage 1 instead (qdrant_hybrid.py, decision 015).
"""

from __future__ import annotations

from typing import Protocol

import numpy as np

Where = dict[str, str]  # payload field -> required value, such as {"law": "gdpr"}


class Store(Protocol):
    """Anything that returns the storage keys closest to a vector, best first."""

    def search(
        self, vector: np.ndarray, k: int, where: Where | None = None
    ) -> list[tuple[str, float]]:
        """The `k` best (key, score) pairs whose payload matches `where`."""
        ...


class NumpyStore:
    """Exact cosine search over L2-normalised vectors: a few thousand passages take ~1 ms."""

    def __init__(self, payloads: list[dict[str, str]], vectors: np.ndarray):
        """One payload per vector row; each payload holds the storage `key`."""
        if len(payloads) != len(vectors):
            raise ValueError(f"{len(payloads)} payloads for {len(vectors)} vectors")
        self.payloads, self.vectors = payloads, vectors.astype(np.float32)

    def search(
        self, vector: np.ndarray, k: int, where: Where | None = None
    ) -> list[tuple[str, float]]:
        """The `k` keys with the highest dot product (cosine for unit vectors), best first."""
        scores = self.vectors @ vector.astype(np.float32)
        rows = np.argsort(-scores, kind="stable").tolist()  # stable: ties keep corpus order
        if where:
            rows = [i for i in rows if all(self.payloads[i][f] == v for f, v in where.items())]
        return [(self.payloads[i]["key"], float(scores[i])) for i in rows[:k]]
