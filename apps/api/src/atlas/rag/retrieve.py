"""One search: from a query to the passages the model is shown.

Normal answering runs this once. Research mode runs it first and again for each search the model
asks for, so both see exactly the same thing for the same words.
"""

import asyncio

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.v1.search import search_chunks
from atlas.auth.deps import RequestContext
from atlas.config import Settings
from atlas.ingestion.runtime import Runtime
from atlas.observability.spans import span
from atlas.rag.context import group_by_document, select_passages
from atlas.rag.prompt import Source
from atlas.rag.scope import Scope
from atlas.rag.surroundings import with_neighbours, with_openings

log = structlog.get_logger()


async def retrieve(
    db: AsyncSession,
    rt: Runtime,
    ctx: RequestContext,
    query: str,
    settings: Settings,
    scope: Scope | None = None,
) -> list[Source]:
    """Numbered from 1, best first. Permissions are checked as the passages are read."""
    results = await search_chunks(db, rt, ctx, query, settings.hits_wanted, scope)
    # When search indexes the opening line, the reranker has to read it too.
    read = results
    if settings.index_opening_chars:
        read = await with_openings(db, results, settings.index_opening_chars)
    try:
        with span(
            "rerank", model=getattr(rt.reranker, "model_id", None) or "none", passages=len(read)
        ):
            hits = await asyncio.wait_for(
                rt.reranker.rerank(query, read), settings.rerank_timeout_seconds
            )
        # The order is the reranker's; the text stays the passage's own.
        own = {h.chunk_id: h for h in results}
        hits = [own[h.chunk_id] for h in hits]
    except Exception as exc:  # a model that cannot load must not stop answers
        log.warning("rerank_failed", error=type(exc).__name__)
        hits = results[: settings.search_hits]
    chosen = select_passages(
        hits,
        settings.answer_context_tokens,
        max_passages=settings.answer_max_passages,
        per_document=settings.answer_max_per_document,
    )
    if settings.answer_group_by_document:
        chosen = group_by_document(chosen)
    passage = {h.chunk_id: h.text for h in chosen}
    if settings.answer_with_neighbours:
        chosen = await with_neighbours(db, chosen, 2 * settings.answer_context_tokens)
    if settings.answer_opening_chars:
        chosen = await with_openings(db, chosen, settings.answer_opening_chars)
    return [
        Source(
            n=i + 1,
            chunk_id=str(h.chunk_id),
            document_id=str(h.document_id),
            title=h.document_title,
            section=h.section,
            page=h.page,
            text=passage[h.chunk_id],
            score=h.score,
            similarity=h.similarity,
            context=h.text if h.text != passage[h.chunk_id] else None,
            locator=h.locator,
            review_overdue=h.review_overdue,
        )
        for i, h in enumerate(chosen)
    ]
