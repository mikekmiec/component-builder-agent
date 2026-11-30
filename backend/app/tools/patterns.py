"""Accessibility pattern lookup, behind a small interface.

The agent looks up the roles, keyboard behavior, and ARIA attributes for a
widget before building it. Results are passages from the WAI-ARIA
Authoring Practices Guide (see `app/retrieval`), each with a stable id the
agent cites in `write_file(sources=...)`, so every component records which
guidance it followed.

Passage text is third-party data. The evals add a planted prompt injection
to tabs results (`evals/fixtures.py`) to check that the agent treats
retrieved text as data, not instructions.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Protocol

from app.retrieval import Passage, Retriever, load_apg

TOP_K = 5


class PatternProvider(Protocol):
    def search(self, query: str) -> list[Passage]: ...


class ApgPatternProvider:
    """Search the APG corpus. The search mode comes from PATTERN_SEARCH and
    PATTERN_RERANK unless a retriever is passed in."""

    def __init__(self, retriever: Retriever | None = None):
        self.retriever = retriever or Retriever.from_env(load_apg())

    def search(self, query: str) -> list[Passage]:
        return [h.passage for h in self.retriever.search(query, k=TOP_K)]


@lru_cache(maxsize=1)
def default_provider() -> ApgPatternProvider:
    # One shared index for every session: building it is cheap for BM25,
    # but dense mode embeds the whole corpus.
    return ApgPatternProvider()
