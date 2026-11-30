"""Okapi BM25 keyword search, in plain Python.

The corpus is a few hundred short passages, so an in-memory inverted index
is fast enough and needs no dependencies. It's the default search backend
and the one CI measures, because it's deterministic.
"""

from __future__ import annotations

import math
import re
from collections import Counter

# Keep hyphenated terms whole ("aria-checked", "tri-state") and also index
# their parts, so "checked" still matches "aria-checked".
_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STOPWORDS = frozenset(
    "a an and are as at be by can for from has have if in into is it its of on or "
    "that the their them then there these this to when where which while with".split()
)


def _stem(word: str) -> str:
    """A deliberately light stemmer: plurals only."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    tokens = []
    for term in _TOKEN.findall(text.lower()):
        parts = term.split("-")
        for t in [term, *parts] if len(parts) > 1 else [term]:
            if t not in STOPWORDS:
                tokens.append(_stem(t))
    return tokens


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(d)) for d in docs]
        self.lengths = [sum(tf.values()) for tf in self.tfs]
        self.avg_length = sum(self.lengths) / max(len(docs), 1)
        df = Counter(t for tf in self.tfs for t in tf)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        terms = [t for t in set(tokenize(query)) if t in self.idf]
        out = []
        for tf, length in zip(self.tfs, self.lengths, strict=True):
            norm = self.k1 * (1 - self.b + self.b * length / self.avg_length)
            out.append(
                sum(self.idf[t] * tf[t] * (self.k1 + 1) / (tf[t] + norm) for t in terms if t in tf)
            )
        return out
