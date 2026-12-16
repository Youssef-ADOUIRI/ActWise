"""Upload the structure-aware chunks to a hybrid Qdrant collection, one per embedder.

    make index         BGE-M3 into actwise_bge_m3_hybrid, in the local Qdrant
                       (docker compose up -d qdrant; QDRANT_LOCAL_URL)
    make index-cloud   the int8 MiniLM into actwise_ft_int8_hybrid, in Qdrant Cloud
                       (QDRANT_URL, QDRANT_API_KEY)
    --cache-only       only fill the embedding cache: the Cloud Run image build

Settings come from the environment or `.env`. Vectors come from the embedding
cache, so a warm cache never loads the model. Each point also holds the passage's
BM25 term weights (decision 015). Running it again recreates the collection.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable

from dotenv import load_dotenv

from actwise.retrieval.bm25 import BM25
from actwise.retrieval.dense import CACHE_DIR, build_store
from actwise.retrieval.embedders import Embedder
from actwise.retrieval.passages import chunk_passages
from actwise.retrieval.qdrant_hybrid import (
    BGE_M3_COLLECTION,
    INT8_COLLECTION,
    Collection,
    QdrantHybrid,
)
from actwise.retrieval.systems import bge_m3, minilm_int8

INDEXES: dict[str, tuple[Collection, Callable[[], Embedder]]] = {
    "bge-m3": (BGE_M3_COLLECTION, bge_m3),
    "ft-int8": (INT8_COLLECTION, minilm_int8),
}


def main() -> None:
    """Embed whatever is missing, then upsert every chunk into the embedder's collection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--embedder", choices=INDEXES, default="bge-m3")
    parser.add_argument(
        "--cache-only", action="store_true", help="fill the embedding cache, no upload (the image)"
    )
    args = parser.parse_args()
    collection, build = INDEXES[args.embedder]
    passages = chunk_passages()
    store = build_store(passages, build(), CACHE_DIR)
    if args.cache_only:
        print(f"cached {len(passages)} passage vectors in {CACHE_DIR}")
        return
    load_dotenv()  # .env fills in what the environment doesn't set
    client = collection.client(os.environ, timeout=120)  # an upload takes longer than a query
    QdrantHybrid(client, collection.name, BM25(passages)).index(store.vectors)
    print(f"indexed {len(passages)} passages into {collection.name}")


if __name__ == "__main__":
    main()
