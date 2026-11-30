"""Passage retrieval: BM25, dense, or hybrid, with optional reranking.

- bm25: keyword search. The default; no extra dependencies, deterministic.
- dense: embedding similarity, for paraphrases that share few words.
- hybrid: both, fused with reciprocal rank fusion (RRF), which combines
  rankings without needing the two score scales to be comparable.
- rerank: a cross-encoder rescores the top candidates of any mode. It
  reads the query and passage together, so it's more precise but too slow
  to run over the whole corpus.

Configure with PATTERN_SEARCH=bm25|dense|hybrid and PATTERN_RERANK=1.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.retrieval.bm25 import BM25
from app.retrieval.corpus import Passage

Mode = Literal["bm25", "dense", "hybrid"]
MODES: tuple[Mode, ...] = ("bm25", "dense", "hybrid")
RRF_K = 60  # the usual constant; damps the weight of top ranks
POOL = 20  # candidates passed from first-stage search to fusion or reranking


@dataclass(frozen=True)
class Hit:
    passage: Passage
    score: float


def _index_text(p: Passage) -> str:
    # The pattern name is repeated so a match on it outweighs a passing
    # mention in another pattern's text.
    return f"{p.pattern_name} {p.pattern_name} {p.section}\n{p.text}"


def _ranked(scores: list[float], positive_only: bool) -> list[int]:
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    return [i for i in order if scores[i] > 0] if positive_only else order


class Retriever:
    def __init__(self, passages: Sequence[Passage], mode: Mode = "bm25", rerank: bool = False):
        if mode not in MODES:
            raise ValueError(f"unknown search mode {mode!r}; use one of {MODES}")
        self.passages = list(passages)
        self.mode, self.rerank = mode, rerank
        texts = [_index_text(p) for p in self.passages]
        self._bm25 = BM25(texts) if mode in ("bm25", "hybrid") else None
        self._dense = None
        if mode in ("dense", "hybrid"):
            from app.retrieval.dense import DenseIndex

            self._dense = DenseIndex(texts)

    @classmethod
    def from_env(cls, passages: Sequence[Passage]) -> Retriever:
        mode = os.environ.get("PATTERN_SEARCH", "bm25")
        return cls(passages, mode=mode, rerank=os.environ.get("PATTERN_RERANK") == "1")  # type: ignore[arg-type]

    @property
    def name(self) -> str:
        return self.mode + ("+rerank" if self.rerank else "")

    def _first_stage(self, query: str) -> list[tuple[int, float]]:
        if self._bm25 and not self._dense:
            s = self._bm25.scores(query)
            return [(i, s[i]) for i in _ranked(s, positive_only=True)]
        if self._dense and not self._bm25:
            s = self._dense.scores(query)
            return [(i, s[i]) for i in _ranked(s, positive_only=False)]
        assert self._bm25 and self._dense
        lexical = _ranked(self._bm25.scores(query), positive_only=True)[:POOL]
        semantic = _ranked(self._dense.scores(query), positive_only=False)[:POOL]
        fused: dict[int, float] = {}
        for ranking in (lexical, semantic):
            for rank, i in enumerate(ranking):
                fused[i] = fused.get(i, 0.0) + 1 / (RRF_K + rank + 1)
        return sorted(fused.items(), key=lambda x: -x[1])

    def search(self, query: str, k: int = 5) -> list[Hit]:
        candidates = self._first_stage(query)
        if self.rerank and candidates:
            from app.retrieval.dense import rerank_scores

            pool = candidates[:POOL]
            scores = rerank_scores(query, [_index_text(self.passages[i]) for i, _ in pool])
            candidates = sorted(zip((i for i, _ in pool), scores, strict=True), key=lambda x: -x[1])
        return [Hit(self.passages[i], score) for i, score in candidates[:k]]
