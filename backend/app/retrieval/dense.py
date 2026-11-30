"""Optional neural search: local embeddings and a cross-encoder reranker.

Both run on CPU through fastembed (ONNX, no PyTorch) and are only needed
for the `dense` and `hybrid` search modes and for reranking. Install them
with `uv sync --group retrieval`. The first use downloads the models
(about 100 MB) to fastembed's cache.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

EMBED_MODEL = "BAAI/bge-small-en-v1.5"
RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"


def _fastembed() -> Any:
    try:
        import fastembed
    except ImportError:
        raise RuntimeError(
            "dense search and reranking need the optional retrieval dependencies: "
            "uv sync --group retrieval"
        ) from None
    return fastembed


@lru_cache(maxsize=1)
def _embedder() -> Any:
    return _fastembed().TextEmbedding(EMBED_MODEL)


@lru_cache(maxsize=1)
def _reranker() -> Any:
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    _fastembed()
    return TextCrossEncoder(RERANK_MODEL)


class DenseIndex:
    """Cosine similarity over normalized passage embeddings."""

    def __init__(self, docs: list[str]) -> None:
        _fastembed()  # a clear install hint before anything else can fail
        import numpy as np  # installed with fastembed

        self._np = np
        self.vectors = np.array(list(_embedder().passage_embed(docs)))
        self.vectors /= np.linalg.norm(self.vectors, axis=1, keepdims=True)

    def scores(self, query: str) -> list[float]:
        q = next(iter(_embedder().query_embed([query])))
        q = q / self._np.linalg.norm(q)
        return (self.vectors @ q).tolist()


def rerank_scores(query: str, docs: list[str]) -> list[float]:
    return list(_reranker().rerank(query, docs))
