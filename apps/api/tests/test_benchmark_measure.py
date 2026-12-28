"""The benchmark's own arithmetic and plumbing, checked with an index that is exact.

The in-memory index scans everything, so its recall must be 1.0 in every cell. If the harness
mapped chunk ids wrongly, used the wrong caller or the wrong answer key, it would not be. A
deliberately bad index must score badly, or a recall of 1.0 would mean nothing.
"""

import uuid
from typing import Any

import httpx
import numpy as np
import pytest

from atlas.evaluation.benchmark.corpus import Caller, Corpus, CorpusSpec, build_corpus
from atlas.evaluation.benchmark.corpus import topic_queries as make_queries
from atlas.evaluation.benchmark.engines import parse_size
from atlas.evaluation.benchmark.measure import (
    load,
    make_cells,
    measure_cell,
    measure_changes,
    measure_keywords,
    percentiles,
)
from atlas.evaluation.benchmark.scoped import measure_scoped
from atlas.ingestion.embeddings import HashEmbedder
from atlas.ingestion.index import MemoryIndex, OpenSearchIndex, SearchIndex
from atlas.ingestion.qdrant_index import QdrantIndex
from test_benchmark_corpus import WORDS
from test_index_contract import OPENSEARCH_URL, QDRANT_URL, _reachable

SPEC = CorpusSpec(
    seed=3,
    chunks=1500,
    topics=30,
    projects=40,
    words_per_topic=60,
    common_words=80,
    words_per_chunk=30,
)
DIM = 32


@pytest.fixture(scope="module")
def small() -> tuple[Corpus, np.ndarray, np.ndarray, list[Any]]:
    corpus = build_corpus(SPEC, WORDS)
    pool = make_queries(corpus, 200)
    embed = HashEmbedder(DIM)
    vectors = np.array([embed._vec(t) for t in corpus.texts], dtype=np.float32)
    queries = np.array([embed._vec(q.text) for q in pool], dtype=np.float32)
    return corpus, vectors, queries, pool


def cells_for(corpus: Corpus, pool: list[Any]) -> list[Any]:
    return make_cells(corpus, pool, per_cell=16, callers_per_cell=2, targets=(0.25, 0.10))


async def recall_of(index: SearchIndex, small: Any, wanted: int = 10) -> list[dict[str, Any]]:
    corpus, vectors, queries, pool = small
    await load(index, corpus, vectors)
    ids = {corpus.chunk_id(i): i for i in range(len(corpus))}

    async def search(caller: Caller, vector: np.ndarray) -> list[tuple[uuid.UUID, float]]:
        got = await index.knn(corpus.tenant_id, list(caller.principals), vector.tolist(), wanted)
        return got[:10]

    return [
        await measure_cell(c, corpus, vectors, queries, search, ids, repeats=1)
        for c in cells_for(corpus, pool)
    ]


async def test_an_exact_index_scores_full_recall_in_every_cell(small: Any) -> None:
    rows = await recall_of(MemoryIndex(), small)
    assert [r["cell"] for r in rows] == [
        "all-100pct",
        "spread-25pct",
        "concentrated-25pct",
        "spread-10pct",
        "concentrated-10pct",
    ]
    assert all(r["recall_at_10_mean"] > 0.999 for r in rows), rows
    assert all(r["queries"] == 16 for r in rows)
    assert all(r["results_the_caller_may_not_see"] == 0 for r in rows)
    assert rows[0]["visible_chunks"] == [1500]


async def test_an_index_that_ignores_the_question_scores_badly(small: Any) -> None:
    class Wrong(MemoryIndex):
        async def knn(self, tenant_id, principals, vector, k, documents=None, without=None):  # type: ignore[no-untyped-def]
            turned = [-x for x in vector]
            return await super().knn(tenant_id, principals, turned, k, documents, without)

    rows = await recall_of(Wrong(), small)
    assert rows[0]["recall_at_10_mean"] < 0.1


async def test_an_index_that_skips_the_permission_filter_loses_recall(small: Any) -> None:
    """Results the caller may not see push out the ones they may, so a leak shows up here too."""

    class Leaky(MemoryIndex):
        def _visible(self, tenant_id, principals, documents=None, without=None):  # type: ignore[no-untyped-def]
            return list(self.docs.values())

    rows = {r["cell"]: r for r in await recall_of(Leaky(), small)}
    assert rows["all-100pct"]["recall_at_10_mean"] > 0.999
    assert rows["concentrated-10pct"]["recall_at_10_mean"] < 0.5
    assert rows["concentrated-10pct"]["results_the_caller_may_not_see"] > 0


@pytest.mark.parametrize("kind", ["opensearch", "qdrant"])
async def test_the_harness_runs_against_the_real_engines(small: Any, kind: str) -> None:
    """Small enough that both engines answer exactly. This catches a broken harness or backend,
    not a slow one."""
    name = f"atlas-test-{uuid.uuid4().hex[:8]}"
    index: Any
    if kind == "opensearch":
        await _reachable(OPENSEARCH_URL, "ATLAS_TEST_OPENSEARCH_URL", "OpenSearch")
        index = OpenSearchIndex(
            OPENSEARCH_URL, name, DIM, refresh=True, hnsw={"m": 16, "ef_construction": 100}
        )
    else:
        await _reachable(QDRANT_URL, "ATLAS_TEST_QDRANT_URL", "Qdrant")
        index = QdrantIndex(QDRANT_URL, name, DIM)
    try:
        rows = await recall_of(index, small, wanted=100 if kind == "opensearch" else 10)
        assert all(r["recall_at_10_mean"] > 0.95 for r in rows), rows
        assert all(r["results_the_caller_may_not_see"] == 0 for r in rows)
        corpus = small[0]
        (everyone,) = corpus.callers("all", 1.0, 1)
        words = await measure_keywords(index, corpus, everyone, limit=20)
        assert words["identifier_whole"]["hit_at_5"] > 0.9, words
        assert words["number"]["hit_at_1"] > 0.9, words
        changed = await measure_changes(index, corpus, documents=5)
        assert changed["documents"] == 5
    finally:
        async with httpx.AsyncClient(timeout=10) as c:
            url = f"{OPENSEARCH_URL}/{name}" if kind == "opensearch" else None
            await (c.delete(url) if url else index.drop())


def test_percentiles_are_in_milliseconds() -> None:
    got = percentiles([i / 1000 for i in range(1, 101)])
    assert got["p50_ms"] == pytest.approx(51)
    assert got["p95_ms"] == pytest.approx(96)
    assert got["p99_ms"] == pytest.approx(100)


def test_docker_sizes_are_read() -> None:
    assert parse_size("1.5GiB") == 1.5 * 1024**3
    assert parse_size("512MiB ") == 512 * 1024**2
    assert parse_size("20kB") == 20_000
    with pytest.raises(ValueError):
        parse_size("--")


async def test_scoped_search_on_an_exact_index_finds_everything_inside_the_scope(
    small: Any,
) -> None:
    corpus, vectors, queries, pool = small
    index = MemoryIndex()
    await load(index, corpus, vectors)
    callers = [*corpus.callers("all", 1.0, 1), *corpus.callers("spread", 0.25, 1)]
    rows = await measure_scoped(
        index, corpus, vectors, queries, pool, callers, sizes=(1, 8), scopes=2, queries=6
    )
    assert len(rows) == 2 * 2 * 2  # callers, kinds of scope, sizes
    assert {r["recall_at_10_mean"] for r in rows} == {1.0}
    assert {r["outside_scope"] for r in rows} == {0}
    assert all(r["documents"] <= r["size"] and r["passages"] > 0 for r in rows)


async def test_scoped_measurement_notices_a_filter_that_is_ignored(small: Any) -> None:
    corpus, vectors, queries, pool = small

    class Ignores(MemoryIndex):
        async def knn(self, tenant_id, principals, vector, k, documents=None, without=None):  # type: ignore[no-untyped-def]
            return await super().knn(tenant_id, principals, vector, k)

    index = Ignores()
    await load(index, corpus, vectors)
    rows = await measure_scoped(
        index,
        corpus,
        vectors,
        queries,
        pool,
        corpus.callers("all", 1.0, 1),
        sizes=(1,),
        scopes=2,
        queries=6,
    )
    assert all(r["outside_scope"] > 0 and r["recall_at_10_mean"] < 0.5 for r in rows)
