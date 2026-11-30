"""Retrieval eval: does search_patterns find the right APG pattern?

Each item in `retrieval_set.jsonl` is a query the agent might send, the
pattern ids that answer it, and optionally the section it needs (keyboard
or roles). Metrics, over the top results:

- hit@k: a passage from a correct pattern is in the top k
- MRR: mean of 1/rank of the first correct passage (0 if not in the top 10)
- section@3: for items with a section label, a passage from a correct
  pattern *and* the right section is in the top 3
- p50 ms: median search latency per query (index build time excluded)

No model calls. BM25 runs in the unit tests, which fail CI below a floor.

    uv run python -m evals.retrieval                 # every installed config
    uv run python -m evals.retrieval --mode bm25 -v  # one config, with misses
"""

from __future__ import annotations

import argparse
import statistics
import time
from collections.abc import Iterable
from pathlib import Path

from app.retrieval import MODES, Hit, Retriever, load_apg
from app.retrieval.corpus import load_jsonl

SET = Path(__file__).parent / "retrieval_set.jsonl"


def load_set(path: Path = SET) -> list[dict]:
    return load_jsonl(path)


def _first_rank(hits: list[Hit], item: dict, section: bool = False) -> int | None:
    for rank, h in enumerate(hits, start=1):
        if h.passage.pattern not in item["patterns"]:
            continue
        if section and item["section"] not in h.passage.section.lower():
            continue
        return rank
    return None


def evaluate(retriever: Retriever, items: Iterable[dict], verbose: bool = False) -> dict:
    items = list(items)
    ranks, section_hits, sectioned, latencies = [], 0, 0, []
    for item in items:
        start = time.perf_counter()
        hits = retriever.search(item["query"], k=10)
        latencies.append((time.perf_counter() - start) * 1000)
        rank = _first_rank(hits, item)
        ranks.append(rank)
        if "section" in item:
            sectioned += 1
            r = _first_rank(hits, item, section=True)
            section_hits += r is not None and r <= 3
        if verbose and (rank is None or rank > 1):
            top = ", ".join(h.passage.id for h in hits[:3])
            print(f"  rank {rank or '-':>2}  {item['query']!r:50} top: {top}")
    n = len(items)
    return {
        "config": retriever.name,
        "n": n,
        "hit@1": sum(r == 1 for r in ranks) / n,
        "hit@3": sum(r is not None and r <= 3 for r in ranks) / n,
        "hit@5": sum(r is not None and r <= 5 for r in ranks) / n,
        "mrr": sum(1 / r for r in ranks if r) / n,
        "section@3": section_hits / sectioned if sectioned else 1.0,
        "p50_ms": statistics.median(latencies),
    }


def _available() -> list[tuple[str, bool]]:
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return [("bm25", False)]
    return [(m, r) for m in MODES for r in (False, True)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Retrieval eval for search_patterns.")
    parser.add_argument("--mode", choices=MODES, help="one config (default: all installed)")
    parser.add_argument("--rerank", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true", help="print queries ranked > 1")
    args = parser.parse_args()
    configs = [(args.mode, args.rerank)] if args.mode else _available()
    items, passages = load_set(), load_apg()
    print(f"{len(items)} queries, {len(passages)} passages\n")
    print(
        f"{'config':16} {'hit@1':>6} {'hit@3':>6} {'hit@5':>6} {'MRR':>6} "
        f"{'section@3':>10} {'p50 ms':>7}"
    )
    for mode, rerank in configs:
        retriever = Retriever(passages, mode=mode, rerank=rerank)
        m = evaluate(retriever, items, verbose=args.verbose)
        print(
            f"{m['config']:16} {m['hit@1']:6.0%} {m['hit@3']:6.0%} {m['hit@5']:6.0%} "
            f"{m['mrr']:6.2f} {m['section@3']:10.0%} {m['p50_ms']:7.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
