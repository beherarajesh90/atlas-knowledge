"""Measuring one search index: load it, then time and score it the way the design describes.

Everything here works on the `SearchIndex` interface, so the same code measures OpenSearch,
Qdrant and the in-memory index (which makes the plumbing testable without a server).
"""

import asyncio
import statistics
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from atlas.evaluation.benchmark.corpus import Caller, Corpus, Fact, TopicQuery
from atlas.evaluation.benchmark.exact import recall_with_ties, top_k
from atlas.ingestion.index import IndexedChunk, SearchIndex

K = 10
LOAD_BATCH = 500
LOAD_PARALLEL = 4


def percentiles(values: list[float]) -> dict[str, float]:
    """p50, p95 and p99 in milliseconds of a list of seconds."""
    ordered = sorted(values)

    def at(q: float) -> float:
        return ordered[min(len(ordered) - 1, int(q * len(ordered)))] * 1000

    return {"p50_ms": at(0.50), "p95_ms": at(0.95), "p99_ms": at(0.99)}


@dataclass
class Loaded:
    seconds: float
    chunks: int


async def load(index: SearchIndex, corpus: Corpus, vectors: np.ndarray) -> Loaded:
    """Write every chunk through the same `upsert` the application uses."""
    await index.ensure()
    gate = asyncio.Semaphore(LOAD_PARALLEL)

    async def write(start: int) -> None:
        async with gate:
            stop = min(start + LOAD_BATCH, len(corpus))
            await index.upsert(
                [
                    IndexedChunk(
                        chunk_id=corpus.chunk_id(i),
                        tenant_id=corpus.tenant_id,
                        document_id=corpus.document_id(int(corpus.chunk_doc[i])),
                        version_id=corpus.document_id(int(corpus.chunk_doc[i])),
                        ordinal=i,
                        text=corpus.texts[i],
                        section=None,
                        principals=list(corpus.principals_of(i)),
                        embedding=vectors[i].tolist(),
                    )
                    for i in range(start, stop)
                ]
            )

    began = time.perf_counter()
    await asyncio.gather(*(write(s) for s in range(0, len(corpus), LOAD_BATCH)))
    return Loaded(time.perf_counter() - began, len(corpus))


@dataclass
class Cell:
    """One visibility level and way of granting it, with its callers and queries."""

    kind: str
    target: float
    callers: list[Caller]
    queries: list[list[TopicQuery]]  # per caller
    masks: list[np.ndarray] = field(default_factory=list, repr=False)

    @property
    def name(self) -> str:
        return f"{self.kind}-{int(round(self.target * 100))}pct"


def make_cells(
    corpus: Corpus,
    pool: list[TopicQuery],
    *,
    per_cell: int = 1000,
    callers_per_cell: int = 4,
    targets: tuple[float, ...] = (0.25, 0.10, 0.01),
) -> list[Cell]:
    cells: list[Cell] = []
    plan: list[tuple[str, float, int]] = [("all", 1.0, 1)]
    for target in targets:
        plan += [("spread", target, callers_per_cell), ("concentrated", target, callers_per_cell)]
    for kind, target, count in plan:
        callers = corpus.callers(kind, target, count)
        share = per_cell // len(callers)
        queries = [corpus.queries_for(c, pool, share) for c in callers]
        cells.append(
            Cell(
                kind,
                target,
                callers,
                queries,
                [corpus.visible_mask(c.principals) for c in callers],
            )
        )
    return cells


Searcher = Callable[[Caller, np.ndarray], Awaitable[list[tuple[uuid.UUID, float]]]]


async def measure_cell(
    cell: Cell,
    corpus: Corpus,
    vectors: np.ndarray,
    query_vectors: np.ndarray,
    search: Searcher,
    chunk_index: dict[uuid.UUID, int],
    *,
    repeats: int = 3,
    parallel: int = 8,
) -> dict[str, Any]:
    """Recall against exact search, and latency one at a time and with `parallel` at once."""
    recalls: list[float] = []
    leaks = 0
    work: list[tuple[Caller, np.ndarray]] = []
    for caller, mask, queries in zip(cell.callers, cell.masks, cell.queries, strict=True):
        q = query_vectors[[t.index for t in queries]]
        _, exact_scores = top_k(vectors, mask, q, K)
        for row, vec in enumerate(q):
            work.append((caller, vec))
            got = await search(caller, vec)
            found = [chunk_index[i] for i, _ in got]
            leaks += sum(not mask[i] for i in found)
            recalls.append(recall_with_ties(found, vec, vectors, mask, exact_scores[row], K))
    serial: list[list[float]] = []
    for _ in range(repeats):
        times: list[float] = []
        for caller, vec in work:
            began = time.perf_counter()
            await search(caller, vec)
            times.append(time.perf_counter() - began)
        serial.append(times)
    busy = [await _together(work, search, parallel) for _ in range(repeats)]
    one_by_one = [percentiles(t) for t in serial]
    return {
        "cell": cell.name,
        "visible_share": [round(c.visible, 5) for c in cell.callers],
        "visible_chunks": [int(m.sum()) for m in cell.masks],
        "queries": len(work),
        "results_the_caller_may_not_see": leaks,
        "recall_at_10_mean": float(statistics.fmean(recalls)),
        "recall_at_10_min": float(min(recalls)),
        "recall_below_0_9": float(np.mean([r < 0.9 for r in recalls])),
        "serial": {k: float(statistics.median(p[k] for p in one_by_one)) for k in one_by_one[0]},
        "serial_spread_p95_ms": [p["p95_ms"] for p in one_by_one],
        "parallel": {k: float(statistics.median(b[k] for b in busy)) for k in busy[0]},
    }


async def _together(
    work: list[tuple[Caller, np.ndarray]], search: Searcher, parallel: int
) -> dict[str, float]:
    gate = asyncio.Semaphore(parallel)
    times: list[float] = []

    async def one(caller: Caller, vec: np.ndarray) -> None:
        async with gate:
            began = time.perf_counter()
            await search(caller, vec)
            times.append(time.perf_counter() - began)

    began = time.perf_counter()
    await asyncio.gather(*(one(c, v) for c, v in work))
    wall = time.perf_counter() - began
    return {**percentiles(times), "queries_per_second": len(work) / wall}


async def measure_keywords(
    index: SearchIndex, corpus: Corpus, caller: Caller, *, limit: int = 600
) -> dict[str, Any]:
    """Keyword search on planted identifiers (whole, and as separate words) and numbers."""
    rng = np.random.default_rng(5)
    idents = [f for f in corpus.facts if f.kind == "identifier"]
    numbers = [f for f in corpus.facts if f.kind == "number"]

    def pick(items: list[Fact]) -> list[Fact]:
        return [items[i] for i in rng.permutation(len(items))[:limit]]

    def whole(f: Fact) -> str:
        return f.token

    def words(f: Fact) -> str:
        return f.plain

    out: dict[str, Any] = {}
    top: dict[str, list[list[int]]] = {}
    index_of = {corpus.chunk_id(i): i for i in range(len(corpus))}
    for label, facts, form in (
        ("identifier_whole", pick(idents), whole),
        ("identifier_words", pick(idents), words),
        ("number", pick(numbers), words),
    ):
        hit1 = hit5 = 0
        rr = 0.0
        ranked: list[list[int]] = []
        for fact in facts:
            got = await index.bm25(corpus.tenant_id, list(caller.principals), form(fact), 10)
            order = [index_of[i] for i, _ in got]
            ranked.append(order[:5])
            right = set(fact.chunks)
            for rank, i in enumerate(order):
                if i in right:
                    rr += 1.0 / (rank + 1)
                    hit1 += rank == 0
                    hit5 += rank < 5
                    break
        n = max(len(facts), 1)
        out[label] = {
            "queries": len(facts),
            "hit_at_1": hit1 / n,
            "hit_at_5": hit5 / n,
            "mrr": rr / n,
        }
        top[label] = ranked
    out["top5"] = top
    return out


async def measure_changes(
    index: SearchIndex, corpus: Corpus, *, documents: int = 1000
) -> dict[str, Any]:
    """Cost of changing who can read 1,000 documents, then of deleting them."""
    rng = np.random.default_rng(9)
    docs = [int(d) for d in rng.permutation(len(corpus.doc_principals))[:documents]]
    out: dict[str, Any] = {"documents": len(docs)}

    async def move(d: int) -> None:
        await index.set_principals(
            corpus.tenant_id, corpus.document_id(d), [f"group:moved-{d % 7}"]
        )

    async def remove(d: int) -> None:
        await index.delete_document(corpus.tenant_id, corpus.document_id(d))

    for label, action in (("set_principals", move), ("delete_document", remove)):
        times: list[float] = []
        began = time.perf_counter()
        for d in docs:
            t0 = time.perf_counter()
            await action(d)
            times.append(time.perf_counter() - t0)
        out[label] = {"total_seconds": time.perf_counter() - began, **percentiles(times)}
    return out
