"""Benchmark one configuration of one engine and write the numbers to a JSON file.

    python -m atlas.evaluation.benchmark.run --engine qdrant --size 100000 --name default

Needs Docker and the corpus embeddings (`python -m atlas.evaluation.benchmark.prepare`). Starts
its own container with fixed limits, loads the corpus, waits until the graph is complete,
measures every visibility cell at each search effort, measures keyword search and changes, and
removes the container. See docs/design/0.3-measured-retrieval.md for what is measured and why.
"""

import argparse
import asyncio
import json
import os
import platform
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from atlas.evaluation.benchmark.corpus import Caller, CorpusSpec, topic_queries
from atlas.evaluation.benchmark.engines import Engine, settle
from atlas.evaluation.benchmark.measure import (
    K,
    load,
    make_cells,
    measure_cell,
    measure_changes,
    measure_keywords,
)
from atlas.evaluation.benchmark.prepare import load_corpus
from atlas.ingestion.index import OpenSearchIndex, SearchIndex
from atlas.ingestion.qdrant_index import QdrantIndex, QdrantSettings

MODEL_SLUG = "baai-bge-small-en-v1-5"
DIMENSION = 384


def make_index(args: argparse.Namespace, engine: Engine, name: str) -> SearchIndex:
    if args.engine == "opensearch":
        hnsw: dict[str, Any] = {}
        if args.m:
            hnsw["m"] = args.m
        if args.ef_construct:
            hnsw["ef_construction"] = args.ef_construct
        if args.encoder:
            hnsw["encoder"] = json.loads(args.encoder)
        return OpenSearchIndex(engine.url, name, DIMENSION, hnsw=hnsw or None)
    defaults = QdrantSettings()
    return QdrantIndex(
        engine.url,
        name,
        DIMENSION,
        settings=QdrantSettings(
            m=args.m or defaults.m,
            ef_construct=args.ef_construct or defaults.ef_construct,
            payload_m=args.payload_m,
            full_scan_threshold=args.full_scan_threshold,
            quantization=args.quantization,
            acorn=args.acorn,
            indexing_threshold=args.indexing_threshold,
        ),
    )


def searcher(index: SearchIndex, tenant: uuid.UUID, effort: int | None):  # type: ignore[no-untyped-def]
    """The production `knn` call for the top 10. Search effort is Qdrant's `hnsw_ef`. For
    OpenSearch's Lucene engine it is the number of candidates searched (`k`), with `size` at 10."""
    if isinstance(index, OpenSearchIndex | QdrantIndex):
        index.tune_search(ef_search=effort)

    async def search(caller: Caller, vector: np.ndarray) -> list[tuple[uuid.UUID, float]]:
        return await index.knn(tenant, list(caller.principals), vector.tolist(), K)

    return search


async def bench(args: argparse.Namespace, engine: Engine) -> dict[str, Any]:
    print(f"building the corpus ({args.size} chunks)", flush=True)
    corpus = load_corpus(CorpusSpec(seed=args.seed)).prefix(args.size)
    cache = Path(args.cache)
    vectors = np.load(cache / f"vectors-{args.seed}-{MODEL_SLUG}.npy", mmap_mode="r")[: args.size]
    vectors = np.ascontiguousarray(vectors)
    query_vectors = np.load(cache / f"queries-{args.seed}-{MODEL_SLUG}.npy")
    pool = topic_queries(corpus, len(query_vectors))
    cells = make_cells(corpus, pool, per_cell=args.queries)
    chunk_index = {corpus.chunk_id(i): i for i in range(len(corpus))}

    index = make_index(args, engine, "bench")
    idle = engine.memory_mb()
    print("loading", flush=True)
    loaded = await load(index, corpus, vectors)
    settled = settle(engine, "bench", len(corpus))
    print(f"loaded in {loaded.seconds:.0f} s, settled in {settled['seconds']:.0f} s", flush=True)
    result: dict[str, Any] = {
        "engine": args.engine,
        "version": engine.version,
        "config": {
            k: v
            for k, v in vars(args).items()
            if k
            in (
                "m",
                "ef_construct",
                "payload_m",
                "full_scan_threshold",
                "indexing_threshold",
                "quantization",
                "acorn",
                "encoder",
            )
        },
        "name": args.name,
        "size": len(corpus),
        "seed": args.seed,
        "vocabulary_digest": corpus.vocabulary_digest,
        "limits": engine.limits(),
        "machine": {
            "platform": platform.platform(),
            "logical_cpus": os.cpu_count(),
            "python": platform.python_version(),
        },
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "startup_seconds": engine.startup_seconds,
        "image_mb": engine.image_mb,
        "load_seconds": loaded.seconds,
        "settle": settled,
        "memory_mb": {"idle": idle, "after_load": engine.memory_mb()},
        "disk_mb": engine.disk_mb(),
        "efforts": {},
    }
    for effort in args.efforts:
        search = searcher(index, corpus.tenant_id, effort)
        rows = []
        for cell in cells:
            row = await measure_cell(
                cell, corpus, vectors, query_vectors, search, chunk_index, repeats=args.repeats
            )
            rows.append(row)
            print(
                f"effort {effort}: {row['cell']:<20} recall {row['recall_at_10_mean']:.4f}"
                f"  p50 {row['serial']['p50_ms']:.2f} ms  p95 {row['serial']['p95_ms']:.2f} ms"
                f"  p95 x8 {row['parallel']['p95_ms']:.2f} ms"
                f"  {row['parallel']['queries_per_second']:.0f} q/s",
                flush=True,
            )
        result["efforts"][str(effort)] = rows
    if isinstance(index, QdrantIndex) and args.exact_baseline:
        index.tune_search(exact=True)
        search = searcher(index, corpus.tenant_id, None)
        result["exact_scan"] = [
            await measure_cell(c, corpus, vectors, query_vectors, search, chunk_index, repeats=1)
            for c in cells
        ]
        index.tune_search(exact=False)
    result["memory_mb"]["under_query"] = engine.memory_mb()
    result["memory_mb"]["process_only"] = engine.anonymous_mb()
    if args.keywords:
        everyone = cells[0].callers[0]
        words = await measure_keywords(index, corpus, everyone)
        result["keyword_top5"] = words.pop("top5")
        result["keywords"] = words
        print(json.dumps(words), flush=True)
    if args.changes:
        write_result(args, result)  # a failure while changing documents must not lose the run
        result["changes"] = await measure_changes(index, corpus)
        print(json.dumps(result["changes"]), flush=True)
    return result


def write_result(args: argparse.Namespace, result: dict[str, Any]) -> Path:
    args.out.mkdir(parents=True, exist_ok=True)
    path: Path = args.out / f"{args.engine}-{args.size // 1000}k-{args.name}.json"
    path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--engine", choices=("opensearch", "qdrant"), required=True)
    parser.add_argument("--size", type=int, default=100_000)
    parser.add_argument("--name", required=True, help="a short name for this configuration")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--cache", default="evals/synthetic/cache")
    parser.add_argument("--out", type=Path, default=Path("evals/results/benchmark"))
    parser.add_argument("--queries", type=int, default=1000, help="queries per visibility cell")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--efforts", type=lambda s: [int(x) for x in s.split(",")], default=[100])
    parser.add_argument("--m", type=int, default=0)
    parser.add_argument("--ef-construct", type=int, default=0)
    parser.add_argument("--payload-m", type=int)
    parser.add_argument("--full-scan-threshold", type=int)
    parser.add_argument("--quantization", choices=("scalar", "binary"))
    parser.add_argument("--acorn", action="store_true")
    parser.add_argument(
        "--indexing-threshold",
        type=int,
        default=1000,
        help="Qdrant: KB of vectors per segment before it builds a graph (its default is 10000)",
    )
    parser.add_argument("--encoder", help="OpenSearch HNSW encoder as JSON")
    parser.add_argument("--exact-baseline", action="store_true")
    parser.add_argument("--no-keywords", dest="keywords", action="store_false")
    parser.add_argument("--no-changes", dest="changes", action="store_false")
    parser.add_argument("--cpus", type=float, default=8)
    parser.add_argument("--memory-gb", type=float, default=14)
    parser.add_argument("--heap-gb", type=float, default=4, help="OpenSearch Java heap")
    args = parser.parse_args(argv)
    engine = Engine(args.engine, cpus=args.cpus, memory_gb=args.memory_gb, heap_gb=args.heap_gb)
    engine.start()
    print(f"{args.engine} {engine.version} ready in {engine.startup_seconds:.1f} s", flush=True)
    try:
        result = asyncio.run(bench(args, engine))
    finally:
        engine.stop()
    print(f"wrote {write_result(args, result)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
