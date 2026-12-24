"""The synthetic benchmark corpus: reproducible, nested, with the permissions it claims."""

import numpy as np
import pytest

from atlas.evaluation.benchmark.corpus import (
    Corpus,
    CorpusSpec,
    build_corpus,
    topic_queries,
)
from atlas.evaluation.benchmark.exact import recall_at_k, recall_with_ties, top_k

# Real-looking words are not needed to test structure: any list that is long enough will do.
WORDS = sorted(
    {f"{a}{b}{c}" for a in "bcdfglmnprst" for b in "aeiou" for c in "bdklmnrstvx"}
    | {f"{a}{b}{c}ing" for a in "bcdfglmnprst" for b in "aeiou" for c in "bdklmnrstvx"}
)
SPEC = CorpusSpec(
    seed=3,
    chunks=20000,
    topics=100,
    projects=150,
    words_per_topic=60,
    common_words=80,
    words_per_chunk=40,
)


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return build_corpus(SPEC, WORDS)


def test_the_same_seed_gives_the_same_corpus(corpus: Corpus) -> None:
    again = build_corpus(SPEC, WORDS)
    assert again.texts == corpus.texts
    assert again.doc_principals == corpus.doc_principals
    assert [f.token for f in again.facts] == [f.token for f in corpus.facts]
    other = build_corpus(CorpusSpec(**{**SPEC.__dict__, "seed": 4}), WORDS)
    assert other.texts != corpus.texts


def test_a_smaller_corpus_is_the_start_of_a_larger_one(corpus: Corpus) -> None:
    small = build_corpus(CorpusSpec(**{**SPEC.__dict__, "chunks": 5000}), WORDS)
    assert small.texts == corpus.texts[:5000]
    assert small.doc_principals == corpus.doc_principals[: len(small.doc_principals)]
    cut = corpus.prefix(5000)
    assert cut.texts == small.texts
    assert [f.token for f in cut.facts] == [f.token for f in small.facts]


def test_every_planted_token_is_in_the_chunks_it_names(corpus: Corpus) -> None:
    assert len(corpus.facts) > 100
    for fact in corpus.facts:
        for index in fact.chunks:
            assert (
                fact.token in corpus.texts[index] or f"ticket {fact.token}" in corpus.texts[index]
            )
    # An identifier is also found nowhere else, so the named chunks are the whole answer.
    sample = [f for f in corpus.facts if f.kind == "identifier"][:30]
    for fact in sample:
        holders = {i for i, t in enumerate(corpus.texts) if fact.token in t}
        assert holders == set(fact.chunks)


def test_identifiers_come_in_the_shapes_that_search_must_split(corpus: Corpus) -> None:
    tokens = [f.token for f in corpus.facts if f.kind == "identifier"]
    assert any("_v" in t for t in tokens)
    assert any("_" in t and "_v" not in t for t in tokens)
    assert any("_" not in t and any(c.isupper() for c in t) for t in tokens)


@pytest.mark.parametrize("kind", ["spread", "concentrated"])
@pytest.mark.parametrize("target", [0.25, 0.10, 0.01])
def test_callers_see_about_the_share_they_were_made_for(
    corpus: Corpus, kind: str, target: float
) -> None:
    callers = corpus.callers(kind, target, 3)
    assert len(callers) == 3
    for caller in callers:
        mask = corpus.visible_mask(caller.principals)
        assert abs(float(mask.mean()) - caller.visible) < 1e-9
        assert target / 2 <= caller.visible <= target * 2.5


def test_a_caller_with_every_group_sees_everything(corpus: Corpus) -> None:
    (caller,) = corpus.callers("all", 1.0, 1)
    assert corpus.visible_mask(caller.principals).all()


def test_concentrated_callers_see_few_topics_and_ask_about_others(corpus: Corpus) -> None:
    pool = topic_queries(corpus, 400)
    (caller, *_) = corpus.callers("concentrated", 0.10, 2)
    topics_seen = {
        int(corpus.doc_topic[corpus.chunk_doc[i]])
        for i in np.flatnonzero(corpus.visible_mask(caller.principals))
    }
    assert len(topics_seen) < SPEC.topics  # not the whole corpus
    asked = corpus.queries_for(caller, pool, 100)
    assert len(asked) == 100
    assert all(q.topic not in caller.departments for q in asked)


def test_most_visibility_comes_from_a_few_groups_not_the_workspace_group(corpus: Corpus) -> None:
    shares = [
        float(corpus.visible_mask([corpus.workspace_principal]).mean()),
        float(corpus.visible_mask(["group:dept-0"]).mean()),
    ]
    assert shares[0] < 0.03  # company-wide documents are rare
    assert 0.0 < shares[1] < 0.15


def test_topic_queries_are_not_chunks(corpus: Corpus) -> None:
    queries = topic_queries(corpus, 200)
    texts = set(corpus.texts)
    assert all(q.text not in texts for q in queries)
    assert queries == topic_queries(corpus, 200)  # reproducible


def test_exact_search_matches_a_plain_loop() -> None:
    rng = np.random.default_rng(1)
    vectors = rng.normal(size=(500, 16)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    queries = rng.normal(size=(7, 16)).astype(np.float32)
    queries /= np.linalg.norm(queries, axis=1, keepdims=True)
    mask = rng.random(500) < 0.3
    ids, scores = top_k(vectors, mask, queries, 10)
    for q in range(7):
        sims = [(float(vectors[i] @ queries[q]), i) for i in range(500) if mask[i]]
        want = [i for _, i in sorted(sims, reverse=True)[:10]]
        assert list(ids[q]) == want
        assert scores[q][0] >= scores[q][-1]
    assert not any(not mask[i] for i in ids.ravel())


def test_exact_search_pads_when_little_is_visible() -> None:
    vectors = np.eye(4, dtype=np.float32)
    mask = np.array([True, False, True, False])
    ids, _ = top_k(vectors, mask, np.array([[1, 0, 0, 0]], dtype=np.float32), 5)
    assert list(ids[0]) == [0, 2, -1, -1, -1]
    assert recall_at_k([0, 2], ids[0], 5) == 1.0
    assert recall_at_k([], np.array([-1, -1]), 5) == 1.0  # nothing visible, nothing to miss


def test_recall_counts_the_share_of_the_exact_answer_that_was_found() -> None:
    exact = np.array([5, 6, 7, 8])
    assert recall_at_k([5, 6, 99, 98], exact, 4) == 0.5
    assert recall_at_k([8, 7, 6, 5], exact, 4) == 1.0


def test_equally_near_chunks_are_interchangeable_but_hidden_ones_never_count() -> None:
    vectors = np.array([[1, 0], [1, 0], [1, 0], [0, 1]], dtype=np.float32)
    query = np.array([1, 0], dtype=np.float32)
    mask = np.array([True, True, False, True])
    _, scores = top_k(vectors, mask, query[None, :], 1)
    assert recall_with_ties([0], query, vectors, mask, scores[0], 1) == 1.0
    assert recall_with_ties([1], query, vectors, mask, scores[0], 1) == 1.0  # a tie
    assert recall_with_ties([2], query, vectors, mask, scores[0], 1) == 0.0  # not visible
    assert recall_with_ties([3], query, vectors, mask, scores[0], 1) == 0.0  # not near
