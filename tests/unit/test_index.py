import sys

from actwise.retrieval import index


def test_cache_only_fills_the_embedding_cache_without_qdrant(monkeypatch):
    """The image build (--cache-only) embeds the passages and never opens a Qdrant client."""
    built = []
    monkeypatch.setattr(index, "load_dotenv", lambda: None)
    monkeypatch.setattr(index, "chunk_passages", lambda: ["passage"])
    monkeypatch.setattr(index, "build_store", lambda *args: built.append(args))
    monkeypatch.setitem(index.INDEXES, "ft-int8", (None, lambda: "embedder"))  # None: no client
    monkeypatch.setattr(sys, "argv", ["index", "--embedder", "ft-int8", "--cache-only"])

    index.main()

    assert built == [(["passage"], "embedder", index.CACHE_DIR)]
