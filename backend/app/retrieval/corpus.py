"""The pattern corpus: passages from the WAI-ARIA Authoring Practices Guide.

`data/apg_passages.jsonl` is built by `scripts/build_apg_corpus.py` from a
pinned commit of w3c/aria-practices and committed, so loading it needs no
network. Each passage is one section of one pattern page (long sections
are split), with a stable id like `switch/keyboard_interaction`.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field

DATA = Path(__file__).parent / "data" / "apg_passages.jsonl"


class Passage(BaseModel):
    id: str  # "<pattern>/<section anchor>[-n]", stable across rebuilds of the same commit
    pattern: str  # APG pattern id, e.g. "switch"
    pattern_name: str  # e.g. "Switch"
    section: str  # e.g. "Keyboard Interaction"
    url: str = Field(pattern=r"^https://")  # the app renders it as a link
    text: str


@lru_cache(maxsize=1)
def load_apg() -> tuple[Passage, ...]:
    lines = DATA.read_text(encoding="utf-8").splitlines()
    return tuple(Passage.model_validate_json(line) for line in lines if line.strip())


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
