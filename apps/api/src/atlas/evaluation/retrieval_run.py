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
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx

from atlas.api.v1.search import CANDIDATES, Hit, fuse
from atlas.config import get_settings
from atlas.evaluation.context_lines import ContextFor, model_sentences, title_and_opening
from atlas.evaluation.dataset import Dataset, Evidence, load_dataset
from atlas.evaluation.evidence import compare, found
from atlas.evaluation.metrics import ndcg_at_k, recall_at_k, reciprocal_rank
from atlas.ingestion.chunking import chunk_id, chunk_sections, embed_input, indexed_body, opening_of
from atlas.ingestion.embeddings import Embedder, make_embedder
from atlas.ingestion.index import IndexedChunk, OpenSearchIndex
from atlas.ingestion.parsers import Section, detect_mime, parse, pictures_of
from atlas.ingestion.qdrant_index import QdrantIndex
from atlas.rag.context import select_passages
from atlas.rag.llm import LLM, make_llm
from atlas.rag.query import search_query
from atlas.rag.rerank import NoopReranker, Reranker, make_reranker
from atlas.rag.rewrite import rewrite_query
from atlas.rag.surroundings import add_openings, widen
from atlas.rag.vision import Describer, make_describer

K = 5
NAMESPACE = uuid.UUID("9d0a3b52-1f0e-4c55-9d5b-7a1f2f7f6a10")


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
    split: str = "all",
    context_tokens: int = 2800,
    min_similarity: float = 0.75,
    reranker: Reranker | None = None,
    search_hits: int = 12,
    rewriter: LLM | None = None,
    max_passages: int = 8,
    per_document: int = 5,
    context_for: ContextFor | None = None,
    opening_chars: int = 0,
    neighbours: bool = False,
) -> dict:  # type: ignore[type-arg]
    reranker = reranker or NoopReranker()
    # The same ids every run: keyword scores tie often between near-duplicates, and ties are
    # broken by id.
    tenant = uuid.uuid5(NAMESPACE, dataset.version)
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
    rerank_seconds: list[float] = []
    rewritten: dict[str, str] = {}
    passages: dict[uuid.UUID, IndexedChunk] = {}
    lines: dict[uuid.UUID, str] = {}  # context added to what search and the reranker read
    openings: dict[uuid.UUID, str] = {}
    places: dict[uuid.UUID, tuple[uuid.UUID, int, str | None, str]] = {}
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
            context = (
                await context_for(Path(doc).stem, chunks) if context_for else [""] * len(chunks)
            )
            opening = opening_of(chunks[0].text, opening_chars) if chunks else ""
            bodies = [indexed_body(c.text, c.ordinal, opening) for c in chunks]
            vectors = await embedder.embed_documents(
                [
                    "\n".join(p for p in (line, embed_input(c.section, body)) if p)
                    for line, c, body in zip(context, chunks, bodies, strict=True)
                ]
            )
            version = uuid.uuid5(tenant, doc)
            document = uuid.uuid5(tenant, "doc:" + doc)
            indexed = []
            for c, v, line in zip(chunks, vectors, context, strict=True):
                cid = chunk_id(version, c.ordinal, c.text)
                chunk_doc[cid] = doc
                lines[cid] = line
                openings[cid] = opening
                places[cid] = (version, c.ordinal, c.section, c.text)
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
            passages.update({c.chunk_id: c for c in indexed})
            await index.upsert(
                [
                    replace(
                        c,
                        text="\n".join(
                            p
                            for p in (
                                lines[c.chunk_id],
                                indexed_body(c.text, c.ordinal, openings[c.chunk_id]),
                            )
                            if p
                        ),
                    )
                    for c in indexed
                ]
            )

        configs: dict[str, dict[str, list[float]]] = {
            c: {"recall": [], "mrr": [], "ndcg": []} for c in ("bm25", "vector", "hybrid")
        }
        leaks = 0
        per_case = []
        by_format: dict[str, dict[str, list[float]]] = {c: {} for c in configs}
        cases = [c for c in dataset.cases if split == "all" or c.split == split]
        for case in cases:
            if rewriter and case.previous_question:
                query, _ = await rewrite_query(
                    rewriter, case.question, [case.previous_question], seconds=60
                )
                rewritten[case.id] = query
            else:
                query = search_query(case.question, case.previous_question)
            principals = [f"group:{g}" for g in case.caller_groups]
            lexical = await index.bm25(tenant, principals, query, CANDIDATES)
            semantic = await index.knn(
                tenant, principals, await embedder.embed_query(query), CANDIDATES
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

            similarity = dict(semantic)
            hits = [
                Hit(
                    chunk_id=cid,
                    document_id=passages[cid].document_id,
                    document_title=Path(chunk_doc[cid]).stem,
                    section=passages[cid].section,
                    page=None,
                    text=passages[cid].text,
                    score=score,
                    similarity=similarity.get(cid),
                )
                for cid, score in fuse([lex_ids, sem_ids])[:search_hits]
            ]
            dropped: dict[str, str] = {}
            began = time.perf_counter()
            read = hits
            if context_for:
                read = [
                    h.model_copy(update={"text": f"{lines[h.chunk_id]}\n{h.text}"}) for h in hits
                ]
            elif opening_chars:
                read = add_openings(hits, openings)
            read = await reranker.rerank(query, read)
            own = {h.chunk_id: h for h in hits}
            ordered = [own[h.chunk_id] for h in read]
            rerank_seconds.append(time.perf_counter() - began)
            chosen = select_passages(
                ordered,
                context_tokens,
                dropped,
                max_passages=max_passages,
                per_document=per_document,
            )

            shown = chosen
            if neighbours:
                shown = widen(shown, places, list(places.values()), 2 * context_tokens)
            if opening_chars:
                shown = add_openings(shown, openings)

            def with_heading(cid: uuid.UUID) -> tuple[str, str]:
                c = passages[cid]
                return chunk_doc[cid], f"{c.section}\n{c.text}" if c.section else c.text

            if case.evidence:
                first = [with_heading(h.chunk_id) for h in ordered[:K]]
                row["in_top_k"] = found(case.evidence, first)
                read_by_model = [
                    (chunk_doc[h.chunk_id], embed_input(h.section, h.text)) for h in shown
                ]
                row["in_context"] = found(case.evidence, read_by_model)
                # Which pieces arrived, so a two-part miss says which part.
                row["pieces"] = [found([piece], read_by_model) for piece in case.evidence]
                if not row["in_context"]:
                    candidates = {*lex_ids, *sem_ids}
                    row["missed_because"] = sorted(
                        {
                            _why_missed(
                                piece,
                                {c: with_heading(c) for c in candidates},
                                [h.chunk_id for h in hits],
                                [h.chunk_id for h in chosen],
                                dropped,
                            )
                            for piece in case.evidence
                        }
                        - {"found"}
                    )
            # The similarity gate: would this question be declined before the model sees it?
            scores = [h.similarity for h in chosen]
            row["stopped_by_gate"] = not scores or (
                all(x is not None for x in scores)
                and max(x for x in scores if x is not None) < min_similarity
            )
            row["should_abstain"] = case.should_abstain
            leaks += sum(1 for h in chosen if chunk_doc[h.chunk_id] not in visible)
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
        "split": split,
        "search_hits": search_hits,
        "passages": [max_passages, per_document, context_tokens],
        "rewriter": getattr(rewriter, "model", None),
        "rewritten": rewritten,
        # A rewrite that fell back reads exactly like the old rule; a run with any is suspect.
        "rewrites_fell_back": sorted(
            c.id
            for c in cases
            if c.id in rewritten
            and rewritten[c.id] == search_query(c.question, c.previous_question)
        ),
        "reranker": getattr(reranker, "model_id", None),
        "rerank_ms_median": round(statistics.median(rerank_seconds) * 1000, 1),
        "cases_scored": len(configs["hybrid"]["recall"]),
        "evidence": _evidence_summary(per_case),
        "similarity_gate": {
            "threshold": min_similarity,
            "answerable_stopped": sum(
                r["stopped_by_gate"] for r in per_case if r["should_abstain"] is False
            ),
            "unanswerable_stopped": sum(
                r["stopped_by_gate"] for r in per_case if r["should_abstain"] is True
            ),
        },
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


def _why_missed(
    piece: Evidence,
    candidates: dict[uuid.UUID, tuple[str, str]],
    hits: list[uuid.UUID],
    chosen: list[uuid.UUID],
    dropped: dict[str, str],
) -> str:
    """The furthest a passage holding this piece of evidence got."""
    holding = [c for c, passage in candidates.items() if found([piece], [passage])]
    if not holding:
        return "not_retrieved"  # or no single passage holds it
    if any(c in chosen for c in holding):
        return "found"
    reasons = [dropped[str(c)] for c in holding if str(c) in dropped]
    return reasons[0] if reasons else "below_the_top_hits" if not set(holding) & set(hits) else "?"


def _evidence_summary(rows: list[dict]) -> dict:  # type: ignore[type-arg]
    scored = [r for r in rows if "in_context" in r]
    if not scored:
        return {}

    def block(sub: list[dict]) -> dict:  # type: ignore[type-arg]
        return {
            "cases": len(sub),
            f"in_top_{K}": round(statistics.mean(r["in_top_k"] for r in sub), 3),
            "in_context": round(statistics.mean(r["in_context"] for r in sub), 3),
        }

    kinds = sorted({r["kind"] for r in scored})
    return {
        "all": block(scored),
        "by_kind": {k: block([r for r in scored if r["kind"] == k]) for k in kinds},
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
    p.add_argument(
        "--split",
        choices=("calibration", "report", "all"),
        help="default: calibration for a set scored on passages, so the report half stays unseen",
    )
    p.add_argument("--rerank", action="store_true", help="reorder with the local cross-encoder")
    p.add_argument("--rewrite", action="store_true", help="rewrite follow-ups with the llm_* model")
    p.add_argument(
        "--context",
        choices=("opening", "model"),
        help="context added for search: the document's opening, or a model's sentence",
    )
    p.add_argument("--opening-chars", type=int, default=0, help="as ATLAS_*_OPENING_CHARS")
    p.add_argument("--neighbours", action="store_true", help="as ATLAS_ANSWER_WITH_NEIGHBOURS")
    p.add_argument("--hits", type=int, help="search results taken before passages are chosen")
    p.add_argument(
        "--compare", type=Path, help="an earlier result to count wins and losses against"
    )
    args = p.parse_args()
    settings = get_settings()
    backend = args.backend or settings.search_backend
    describer = make_describer(settings) if args.describe else None
    if args.describe and describer is None:
        raise SystemExit(
            "No vision model is configured (ATLAS_VISION_PROVIDER and ATLAS_VISION_MODEL)."
        )
    dataset = load_dataset(args.dataset)
    split = args.split or ("calibration" if any(c.evidence for c in dataset.cases) else "all")
    result = asyncio.run(
        run(
            dataset,
            args.dataset,
            make_embedder(settings),
            settings.qdrant_url if backend == "qdrant" else settings.opensearch_url,
            describer,
            backend,
            api_key=settings.qdrant_api_key,
            split=split,
            context_tokens=settings.answer_context_tokens,
            max_passages=settings.answer_max_passages,
            per_document=settings.answer_max_per_document,
            min_similarity=settings.answer_min_similarity,
            reranker=make_reranker(
                settings.model_copy(update={"reranker": "local"}) if args.rerank else settings
            ),
            rewriter=make_llm(settings) if args.rewrite else None,
            opening_chars=args.opening_chars,
            neighbours=args.neighbours,
            context_for={
                "opening": title_and_opening,
                "model": model_sentences(
                    make_llm(settings), args.dataset / "context-sentences.json"
                )
                if args.context == "model"
                else None,
                None: None,
            }[args.context],
            search_hits=args.hits
            or (settings.rerank_hits if args.rerank else settings.hits_wanted),
        )
    )
    if args.compare:
        result["compared"] = compare(json.loads(args.compare.read_text("utf-8")), result)
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))


if __name__ == "__main__":
    main()
