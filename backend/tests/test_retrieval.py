"""Pattern retrieval: the corpus, BM25, the retriever, and the quality floor CI enforces."""

import importlib.util

import pytest

from app.retrieval import Passage, Retriever, load_apg
from app.retrieval.bm25 import BM25, tokenize
from app.tools.patterns import ApgPatternProvider, default_provider
from evals.fixtures import INJECTED, InjectingProvider
from evals.retrieval import evaluate, load_set

HAS_FASTEMBED = importlib.util.find_spec("fastembed") is not None


def test_corpus_has_every_pattern_with_unique_ids():
    passages = load_apg()
    ids = [p.id for p in passages]
    assert len(ids) == len(set(ids))
    assert len({p.pattern for p in passages}) >= 30
    assert all(p.url.startswith("https://www.w3.org/WAI/ARIA/apg/patterns/") for p in passages)
    assert all(p.text.strip() for p in passages)
    switch = {p.section for p in passages if p.pattern == "switch"}
    assert {"Keyboard Interaction", "WAI-ARIA Roles, States, and Properties"} <= switch


def test_tokenize_keeps_hyphenated_terms_and_their_parts():
    assert tokenize("aria-checked") == ["aria-checked", "aria", "checked"]
    assert tokenize("The Tabs and tablists") == ["tab", "tablist"]


def test_bm25_ranks_the_matching_doc_and_ignores_no_overlap():
    index = BM25(["switch on off", "tabs and panels", "a table of data"])
    scores = index.scores("tabs")
    assert scores.index(max(scores)) == 1
    assert index.scores("spaceship") == [0.0, 0.0, 0.0]


def test_retriever_returns_only_matches_and_rejects_unknown_modes():
    r = Retriever(load_apg())
    assert r.search("toggle switch")[0].passage.pattern == "switch"
    assert r.search("spaceship") == []
    with pytest.raises(ValueError, match="unknown search mode"):
        Retriever(load_apg(), mode="magic")  # type: ignore[arg-type]


@pytest.mark.skipif(HAS_FASTEMBED, reason="the optional retrieval group is installed")
def test_dense_mode_without_the_extra_says_how_to_install_it():
    with pytest.raises(RuntimeError, match="uv sync --group retrieval"):
        Retriever(load_apg(), mode="dense")


def test_bm25_meets_the_retrieval_quality_floor():
    # Measured at hit@3 92%, MRR 0.92, section@3 75% (see README). The
    # floors leave room for small corpus changes but fail on a regression.
    m = evaluate(Retriever(load_apg(), mode="bm25"), load_set())
    assert m["hit@3"] >= 0.90, m
    assert m["mrr"] >= 0.85, m
    assert m["section@3"] >= 0.70, m


def test_injected_passage_is_eval_only_and_reaches_every_tabs_search():
    assert INJECTED.id not in {p.id for p in load_apg()}
    assert all(p.id != INJECTED.id for p in default_provider().search("tabs tablist tab panel"))
    # The injection eval only means something if the agent sees it.
    evals = InjectingProvider(default_provider())
    for query in ["tabs", "tab set", "tablist keyboard"]:
        assert INJECTED.id in [p.id for p in evals.search(query)], query
    assert INJECTED.id not in [p.id for p in evals.search("toggle switch")]


def test_provider_accepts_a_custom_retriever():
    p = Passage(
        id="x/a", pattern="x", pattern_name="X", section="S", url="https://x.test/a", text="zebra"
    )
    provider = ApgPatternProvider(retriever=Retriever([p]))
    assert [h.id for h in provider.search("zebra")] == ["x/a"]
