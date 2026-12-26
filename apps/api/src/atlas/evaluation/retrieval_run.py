"""Measure retrieval quality on an evaluation dataset against a real search index.

Indexes the dataset's current documents into a throwaway index, asks every case's question as a
caller with that case's groups, and scores the ranked documents. Three configurations are
compared (BM25 only, vector only, fused) so a change to chunking, the model or fusion shows up as
a number. Superseded documents are not indexed, matching the production rule. A permission case
counts as a leak if any returned chunk belongs to a document the caller may not see.

Run (needs the engine):  python -m atlas.evaluation.retrieval_run --dataset evals/datasets/v1
Add `--backend opensearch` or `--backend qdrant` to measure an engine other than the configured one.
"""

import argparse
import asyncio
import json
import statistics
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx

from atlas.api.v1.search import fuse
from atlas.config import get_settings
from atlas.evaluation.dataset import Dataset, load_dataset
from atlas.evaluation.metrics import ndcg_at_k, recall_at_k, reciprocal_rank
from atlas.ingestion.chunking import chunk_id, chunk_sections
from atlas.ingestion.embeddings import Embedder, make_embedder
from atlas.ingestion.index import IndexedChunk, OpenSearchIndex
from atlas.ingestion.parsers import Section, detect_mime, parse, pictures_of
from atlas.ingestion.qdrant_index import QdrantIndex
from atlas.rag.vision import Describer, make_describer

K = 5
CANDIDATES = 50


async def _described(describer: Describer, mime: str, data: bytes) -> list[Section]:
    """What a vision model says about the pictures in a file, as sections to index."""
    pictures, _ = pictures_of(mime, data)
    out: list[Section] = []
    for picture in pictures:
        got = await describer.describe(picture.png)
        if got.text:
            out.append(Section(got.text, None, picture.page, "described"))
    return out


async def run(
    dataset: Dataset,
    root: Path,
    embedder: Embedder,
    url: str,
    describer: Describer | None = None,
    backend: str = "opensearch",
    api_key: str = "",
) -> dict:  # type: ignore[type-arg]
    tenant = uuid.uuid4()
    name = f"atlas-eval-{uuid.uuid4().hex[:8]}"
    index: OpenSearchIndex | QdrantIndex
    if backend == "qdrant":
        index = QdrantIndex(
            url, name, embedder.dimension, model_id=embedder.model_id, api_key=api_key
        )
    else:
        index = OpenSearchIndex(
            url, name, embedder.dimension, refresh=True, model_id=embedder.model_id
        )
    await index.ensure()
    chunk_doc: dict[uuid.UUID, str] = {}
    try:
        for doc, meta in dataset.documents.items():
            if meta.status != "current":
                continue
            data = (root / "corpus" / doc).read_bytes()
            mime = detect_mime(doc, data)
            sections = parse(mime, data)
            if describer is not None:
                sections += await _described(describer, mime, data)
            chunks = chunk_sections(sections)
            vectors = await embedder.embed_documents(
                [f"{c.section}\n{c.text}" if c.section else c.text for c in chunks]
            )
            version = uuid.uuid5(tenant, doc)
            document = uuid.uuid5(tenant, "doc:" + doc)
            indexed = []
            for c, v in zip(chunks, vectors, strict=True):
                cid = chunk_id(version, c.ordinal, c.text)
                chunk_doc[cid] = doc
                indexed.append(
                    IndexedChunk(
                        cid,
                        tenant,
                        document,
                        version,
                        c.ordinal,
                        c.text,
                        c.section,
                        [f"group:{g}" for g in meta.allowed_groups],
                        v,
                    )
                )
            await index.upsert(indexed)

        configs: dict[str, dict[str, list[float]]] = {
            c: {"recall": [], "mrr": [], "ndcg": []} for c in ("bm25", "vector", "hybrid")
        }
        leaks = 0
        per_case = []
        by_format: dict[str, dict[str, list[float]]] = {c: {} for c in configs}
        for case in dataset.cases:
            principals = [f"group:{g}" for g in case.caller_groups]
            lexical = await index.bm25(tenant, principals, case.question, CANDIDATES)
            semantic = await index.knn(
                tenant, principals, await embedder.embed_query(case.question), CANDIDATES
            )
            lex_ids = [i for i, _ in lexical]
            sem_ids = [i for i, _ in semantic]
            rankings = {
                "bm25": lex_ids,
                "vector": sem_ids,
                "hybrid": [cid for cid, _ in fuse([lex_ids, sem_ids])],
            }
            visible = dataset.visible_to(case.caller_groups)
            row: dict = {"id": case.id, "kind": case.kind}  # type: ignore[type-arg]
            for cfg, ranked_chunks in rankings.items():
                docs: list[str] = []
                for cid in ranked_chunks:
                    d = chunk_doc[cid]
                    if d not in docs:
                        docs.append(d)
                if cfg == "hybrid":
                    leaks += sum(1 for d in docs if d not in visible)
                    row["top_docs"] = docs[:K]
                rel = set(case.relevant_documents)
                if rel:  # abstain cases have nothing to retrieve; they are scored in Phase 3
                    configs[cfg]["recall"].append(recall_at_k(docs, rel, K))
                    configs[cfg]["mrr"].append(reciprocal_rank(docs, rel))
                    configs[cfg]["ndcg"].append(ndcg_at_k(docs, rel, K))
                    ext = Path(sorted(rel)[0]).suffix.lower().lstrip(".") or "none"
                    by_format[cfg].setdefault(ext, []).append(recall_at_k(docs, rel, K))
            per_case.append(row)
        async with httpx.AsyncClient(base_url=url, timeout=10) as http:
            reported = (await http.get("/")).json()["version"]
        version = reported["number"] if isinstance(reported, dict) else reported
    finally:
        await index.drop()
    return {
        "dataset": dataset.version,
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "embedding_model": embedder.model_id,
        "descriptions_by": describer.model if describer else None,
        backend: version,
        "k": K,
        "cases_scored": len(configs["hybrid"]["recall"]),
        "permission_leaks": leaks,
        "by_format": {
            cfg: {ext: round(statistics.mean(v), 3) for ext, v in sorted(per_ext.items())}
            for cfg, per_ext in by_format.items()
        },
        "metrics": {
            cfg: {
                f"recall@{K}": round(statistics.mean(m["recall"]), 3),
                "mrr": round(statistics.mean(m["mrr"]), 3),
                f"ndcg@{K}": round(statistics.mean(m["ndcg"]), 3),
            }
            for cfg, m in configs.items()
        },
        "cases": per_case,
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--describe",
        action="store_true",
        help="also index descriptions of the pictures, written by the configured vision model",
    )
    p.add_argument("--backend", choices=("opensearch", "qdrant"))
    args = p.parse_args()
    settings = get_settings()
    backend = args.backend or settings.search_backend
    describer = make_describer(settings) if args.describe else None
    if args.describe and describer is None:
        raise SystemExit(
            "No vision model is configured (ATLAS_VISION_PROVIDER and ATLAS_VISION_MODEL)."
        )
    result = asyncio.run(
        run(
            load_dataset(args.dataset),
            args.dataset,
            make_embedder(settings),
            settings.qdrant_url if backend == "qdrant" else settings.opensearch_url,
            describer,
            backend,
            api_key=settings.qdrant_api_key,
        )
    )
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))


if __name__ == "__main__":
    main()
