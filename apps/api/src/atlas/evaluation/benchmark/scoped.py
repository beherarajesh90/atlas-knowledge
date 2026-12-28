"""How much of the true top 10 a search finds when it is limited to some documents.

    python -m atlas.evaluation.benchmark.scoped --engine qdrant
    python -m atlas.evaluation.benchmark.scoped --engine qdrant --excluded --name excluded

A scoped question filters the vector search by document id. Qdrant builds that index without the
extra graph links that keep filtered search accurate, so this compares what the engine returns
with an exact scan over the same passages, for scopes of one document up to thousands. Scopes are
drawn from what a caller may read, either at random or by subject, and half the queries for a
subject scope are about something else.

Needs Docker and the corpus embeddings (`python -m atlas.evaluation.benchmark.prepare`). Starts
its own container with fixed limits and removes it.
"""

import argparse
import asyncio
import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from atlas.evaluation.benchmark.corpus import (
    Caller,
    Corpus,
    CorpusSpec,
    TopicQuery,
    topic_queries,
)
from atlas.evaluation.benchmark.engines import Engine, settle
from atlas.evaluation.benchmark.exact import recall_with_ties, top_k
from atlas.evaluation.benchmark.measure import K, load, percentiles
from atlas.evaluation.benchmark.prepare import load_corpus
from atlas.evaluation.benchmark.run import DIMENSION, MODEL_SLUG
from atlas.ingestion.index import OpenSearchIndex, SearchIndex
from atlas.ingestion.qdrant_index import QdrantIndex, QdrantSettings

SIZES = (1, 10, 100, 300, 1000, 3000)
EXCLUDED_SIZES = (10, 100, 1000, 3000)  # replaced documents left out of an ordinary question
MODES = ("random", "subject")


def readable_documents(corpus: Corpus, caller: Caller) -> np.ndarray:
    held = set(caller.principals)
    return np.array(
        [i for i, p in enumerate(corpus.doc_principals) if held.intersection(p)], dtype=np.int64
    )


def draw_scope(
    corpus: Corpus, readable: np.ndarray, size: int, mode: str, rng: np.random.Generator
) -> np.ndarray:
    """`size` documents the caller can read, or all of them when there are fewer. A subject
    scope takes whole subjects, one after another, until it is big enough."""
    size = min(size, len(readable))
    if mode == "random":
        return np.sort(rng.choice(readable, size=size, replace=False))
    picked: list[int] = []
    for topic in rng.permutation(corpus.spec.topics):
        same = readable[corpus.doc_topic[readable] == topic]
        picked.extend(int(d) for d in rng.permutation(same)[: size - len(picked)])
        if len(picked) == size:
            break
    return np.sort(np.array(picked, dtype=np.int64))


def draw_queries(
    corpus: Corpus,
    pool: list[TopicQuery],
    scope: np.ndarray,
    mode: str,
    count: int,
    rng: np.random.Generator,
) -> list[TopicQuery]:
    if mode == "random":
        return [pool[i] for i in rng.permutation(len(pool))[:count]]
    subjects = {int(t) for t in corpus.doc_topic[scope]}
    about = [q for q in pool if q.topic in subjects]
    other = [q for q in pool if q.topic not in subjects] or about
    half = count // 2
    chosen = [about[i] for i in rng.permutation(len(about))[:half]]
    return chosen + [other[i] for i in rng.permutation(len(other))[: count - len(chosen)]]


async def measure_scoped(
    index: SearchIndex,
    corpus: Corpus,
    vectors: np.ndarray,
    query_vectors: np.ndarray,
    pool: list[TopicQuery],
    callers: list[Caller],
    *,
    sizes: tuple[int, ...] = SIZES,
    scopes: int = 5,
    queries: int = 40,
    seed: int = 31,
) -> list[dict[str, Any]]:
    """One row per caller, kind of scope and size."""
    chunk_index = {corpus.chunk_id(i): i for i in range(len(corpus))}
    rows: list[dict[str, Any]] = []
    for caller in callers:
        readable = readable_documents(corpus, caller)
        visible = corpus.visible_mask(caller.principals)
        principals = list(caller.principals)
        for mode in MODES:
            for size in sizes:
                rng = np.random.default_rng([seed, size, MODES.index(mode), len(corpus)])
                recalls: list[float] = []
                seconds: list[float] = []
                documents_used: list[int] = []
                passages_used: list[int] = []
                leaks = 0
                for _ in range(scopes):
                    scope = draw_scope(corpus, readable, size, mode, rng)
                    mask = visible & np.isin(corpus.chunk_doc, scope)
                    ids: list[uuid.UUID] = [corpus.document_id(int(d)) for d in scope]
                    asked = draw_queries(corpus, pool, scope, mode, queries, rng)
                    q = query_vectors[[t.index for t in asked]]
                    _, exact_scores = top_k(vectors, mask, q, K)
                    for n, vector in enumerate(q):
                        began = time.perf_counter()
                        got = await index.knn(corpus.tenant_id, principals, vector.tolist(), K, ids)
                        seconds.append(time.perf_counter() - began)
                        found = [chunk_index[i] for i, _ in got]
                        leaks += sum(1 for i in found if not mask[i])
                        recalls.append(
                            recall_with_ties(found, vector, vectors, mask, exact_scores[n], K)
                        )
                    documents_used.append(len(scope))
                    passages_used.append(int(mask.sum()))
                rows.append(
                    {
                        "caller": f"{caller.kind}-{int(round(caller.target * 100))}pct",
                        "scope": mode,
                        "size": size,
                        "documents": int(np.mean(documents_used)),
                        "passages": int(np.mean(passages_used)),
                        "queries": len(recalls),
                        "recall_at_10_mean": float(np.mean(recalls)),
                        "recall_at_10_min": float(np.min(recalls)),
                        "outside_scope": leaks,
                        **percentiles(seconds),
                    }
                )
    return rows


async def measure_excluded(
    index: SearchIndex,
    corpus: Corpus,
    vectors: np.ndarray,
    query_vectors: np.ndarray,
    pool: list[TopicQuery],
    callers: list[Caller],
    *,
    sizes: tuple[int, ...] = EXCLUDED_SIZES,
    draws: int = 5,
    queries: int = 40,
    seed: int = 31,
) -> list[dict[str, Any]]:
    """Recall when some readable documents are left out, as replaced ones are. With "subject",
    whole subjects are left out and half the questions are about them, so the nearest passages
    are the excluded ones."""
    chunk_index = {corpus.chunk_id(i): i for i in range(len(corpus))}
    rows: list[dict[str, Any]] = []
    for caller in callers:
        readable = readable_documents(corpus, caller)
        visible = corpus.visible_mask(caller.principals)
        principals = list(caller.principals)
        for mode in MODES:
            for size in sizes:
                rng = np.random.default_rng([seed, size, MODES.index(mode), len(corpus)])
                recalls: list[float] = []
                seconds: list[float] = []
                left_out: list[int] = []
                leaks = 0
                for _ in range(draws):
                    # Never everything: something has to be left to find.
                    out = draw_scope(corpus, readable, min(size, len(readable) // 2), mode, rng)
                    mask = visible & ~np.isin(corpus.chunk_doc, out)
                    ids: list[uuid.UUID] = [corpus.document_id(int(d)) for d in out]
                    asked = draw_queries(corpus, pool, out, mode, queries, rng)
                    q = query_vectors[[t.index for t in asked]]
                    _, exact_scores = top_k(vectors, mask, q, K)
                    for n, vector in enumerate(q):
                        began = time.perf_counter()
                        got = await index.knn(
                            corpus.tenant_id, principals, vector.tolist(), K, without=ids
                        )
                        seconds.append(time.perf_counter() - began)
                        found = [chunk_index[i] for i, _ in got]
                        leaks += sum(1 for i in found if not mask[i])
                        recalls.append(
                            recall_with_ties(found, vector, vectors, mask, exact_scores[n], K)
                        )
                    left_out.append(len(out))
                rows.append(
                    {
                        "caller": f"{caller.kind}-{int(round(caller.target * 100))}pct",
                        "excluded": mode,
                        "size": size,
                        "documents": int(np.mean(left_out)),
                        "queries": len(recalls),
                        "recall_at_10_mean": float(np.mean(recalls)),
                        "recall_at_10_min": float(np.min(recalls)),
                        "returned_excluded_or_hidden": leaks,
                        **percentiles(seconds),
                    }
                )
    return rows


def _index(engine: Engine, args: argparse.Namespace) -> SearchIndex:
    if args.engine == "opensearch":
        return OpenSearchIndex(engine.url, "bench", DIMENSION, scan_scoped=not args.graph)
    # As the application runs it. The lower indexing threshold makes Qdrant build its graph at
    # this size, as the other benchmark runs do.
    settings = QdrantSettings(indexing_threshold=1000, scan_scoped=not args.graph)
    return QdrantIndex(engine.url, "bench", DIMENSION, settings=settings)


async def bench(args: argparse.Namespace, engine: Engine) -> dict[str, Any]:
    print(f"building the corpus ({args.size} chunks)", flush=True)
    corpus = load_corpus(CorpusSpec(seed=args.seed)).prefix(args.size)
    cache = Path(args.cache)
    vectors = np.load(cache / f"vectors-{args.seed}-{MODEL_SLUG}.npy", mmap_mode="r")[: args.size]
    vectors = np.ascontiguousarray(vectors)
    query_vectors = np.load(cache / f"queries-{args.seed}-{MODEL_SLUG}.npy")
    pool = topic_queries(corpus, len(query_vectors))
    callers = [
        *corpus.callers("all", 1.0, 1),
        *corpus.callers("spread", 0.25, 1),
        *corpus.callers("concentrated", 0.25, 1),
    ]
    index = _index(engine, args)
    print("loading", flush=True)
    await load(index, corpus, vectors)
    settle(engine, "bench", len(corpus))
    if args.excluded:
        rows = await measure_excluded(index, corpus, vectors, query_vectors, pool, callers)
        for r in rows:
            print(
                f"{r['caller']:<19} {r['excluded']:<8} {r['documents']:>5} left out"
                f"  recall {r['recall_at_10_mean']:.4f}  p50 {r['p50_ms']:.1f} ms"
                f"  p95 {r['p95_ms']:.1f} ms  wrong {r['returned_excluded_or_hidden']}",
                flush=True,
            )
    else:
        rows = await measure_scoped(index, corpus, vectors, query_vectors, pool, callers)
    for r in [] if args.excluded else rows:
        print(
            f"{r['caller']:<19} {r['scope']:<8} {r['size']:>5} docs {r['passages']:>6} passages"
            f"  recall {r['recall_at_10_mean']:.4f}  p50 {r['p50_ms']:.1f} ms"
            f"  p95 {r['p95_ms']:.1f} ms  outside {r['outside_scope']}",
            flush=True,
        )
    return {
        "engine": args.engine,
        "version": engine.version,
        "graph": args.graph,
        "size": len(corpus),
        "seed": args.seed,
        "limits": engine.limits(),
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--engine", choices=("opensearch", "qdrant"), required=True)
    parser.add_argument("--size", type=int, default=100_000)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--graph", action="store_true", help="walk the graph instead of scanning the scope"
    )
    parser.add_argument(
        "--excluded", action="store_true", help="leave documents out instead of keeping to them"
    )
    parser.add_argument("--name", default="scoped")
    parser.add_argument("--cache", default="evals/synthetic/cache")
    parser.add_argument("--out", type=Path, default=Path("evals/results/benchmark"))
    parser.add_argument("--cpus", type=float, default=8)
    parser.add_argument("--memory-gb", type=float, default=8)
    parser.add_argument("--heap-gb", type=float, default=4, help="OpenSearch Java heap")
    args = parser.parse_args(argv)
    engine = Engine(args.engine, cpus=args.cpus, memory_gb=args.memory_gb, heap_gb=args.heap_gb)
    engine.start()
    print(f"{args.engine} {engine.version} ready", flush=True)
    try:
        result = asyncio.run(bench(args, engine))
    finally:
        engine.stop()
    args.out.mkdir(parents=True, exist_ok=True)
    path: Path = args.out / f"{args.engine}-{args.size // 1000}k-{args.name}.json"
    path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
