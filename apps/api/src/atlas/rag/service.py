"""Answering a question: retrieve, generate, validate, save.

Three steps, and no database connection is held while the model runs (ADR 0012):
  A. authorize, retrieve and save the question           (one transaction)
  .  generate                                            (no connection)
  B. recheck access to the sources, save the answer      (a new transaction)
Events are plain dicts so the same flow serves the streaming and the one-shot endpoint.
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.api.v1.search import search_chunks
from atlas.auth.deps import RequestContext
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_read_content_by_role
from atlas.config import Settings
from atlas.db.session import request_session
from atlas.errors import forbidden, not_found
from atlas.ingestion.runtime import Runtime
from atlas.rag.citations import check
from atlas.rag.context import group_by_document, select_passages
from atlas.rag.history import history_for_model, load_messages
from atlas.rag.llm import LLM, LLMError, Usage
from atlas.rag.prompt import (
    ABSTAIN_TEXT,
    NO_ANSWER,
    PROMPT_VERSION,
    WITHHELD_TEXT,
    Source,
    build_messages,
)
from atlas.rag.query import search_query
from atlas.rag.rewrite import rewrite_query
from atlas.rag.surroundings import with_neighbours, with_openings
from atlas.usage import (
    Limits,
    Pricing,
    check_limits,
    cost_of,
    estimate_tokens,
    finish,
    load_limits,
    pricing_from,
    reserve,
)

log = structlog.get_logger()
Event = dict[str, Any]
STOPPED_TEXT = "The answer was stopped before it finished."
FAILED_TEXT = "The answer could not be completed. Please try again."


@dataclass
class Prepared:
    conversation_id: uuid.UUID
    user_message_id: uuid.UUID
    question: str
    sources: list[Source]
    history: list[Any]
    # (document id, chunk id) behind earlier turns shown to the model as history.
    inherited: list[tuple[uuid.UUID, uuid.UUID]]
    early_abstain: bool
    usage_id: uuid.UUID | None = None
    model: str | None = None  # the workspace's chosen model, if it set one
    pricing: Pricing = field(default_factory=Pricing)
    prompt_chars: int = 0
    rewrite: tuple[str, Usage] | None = None  # model and usage of the follow-up rewrite
    in_full: str | None = None  # the rewritten question, when the model is shown it


def _title(question: str) -> str:
    one_line = " ".join(question.split())
    return one_line[:80] or "New conversation"


def source_event(s: Source) -> dict[str, Any]:
    return {
        "n": s.n,
        "document_id": s.document_id,
        "chunk_id": s.chunk_id,
        "title": s.title,
        "section": s.section,
        "page": s.page,
        "text": s.text,
        "context": s.context,
        "similarity": s.similarity,
    }


def _relevant(sources: list[Source], threshold: float) -> bool:
    """False when every passage has a similarity score and the best one is below the threshold.
    A passage with no score was found by keywords only, which is not the same as irrelevant."""
    if not sources:
        return False
    if any(s.similarity is None for s in sources):
        return True
    return max(s.similarity or 0.0 for s in sources) >= threshold


async def _rewritten(
    engine: AsyncEngine,
    rt: Runtime,
    settings: Settings,
    ctx: RequestContext,
    question: str,
    conversation_id: uuid.UUID | None,
) -> tuple[str | None, tuple[str, Usage] | None]:
    """A follow-up as a standalone search query. Runs before the answering transaction, so no
    database connection waits for a model. The limits are checked first, so someone over them
    cannot make model calls; the transaction that follows is what counts the question."""
    if not settings.rewrite_follow_ups or conversation_id is None:
        return None, None
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        limits = await load_limits(db)
        await check_limits(db, limits)
        previous = await load_messages(db, ctx, conversation_id)
    earlier = [m.content for m in previous if m.role == "user"]
    if not earlier:
        return None, None
    llm = rt.llm_for(limits.model)
    query, usage = await rewrite_query(llm, question, earlier, settings.rewrite_timeout_seconds)
    return query, None if usage is None else (llm.model, usage)


async def prepare(
    engine: AsyncEngine,
    rt: Runtime,
    settings: Settings,
    ctx: RequestContext,
    question: str,
    conversation_id: uuid.UUID | None,
) -> Prepared:
    if not can_read_content_by_role(ctx.role):
        raise forbidden("Your role cannot ask questions about document content.")
    rewritten, rewrite = await _rewritten(engine, rt, settings, ctx, question, conversation_id)
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        # First thing: the limit check. A refusal rolls this transaction back, so a rejected
        # question leaves no conversation or message behind.
        limits: Limits = await load_limits(db)
        usage_id = await reserve(db, limits)
        previous: list[Any] = []
        if conversation_id is not None:
            found = (
                await db.execute(
                    text("SELECT 1 FROM conversations WHERE id = :c"), {"c": conversation_id}
                )
            ).first()
            if found is None:
                raise not_found("conversation")
            previous = await load_messages(db, ctx, conversation_id)
        else:
            conversation_id = uuid.uuid4()
            await db.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, user_id, title)"
                    " VALUES (:c, app_tenant(), app_user(), :t)"
                ),
                {"c": conversation_id, "t": _title(question)},
            )
        # Retrieval always runs again with the caller's current permissions.
        last_question = next((m.content for m in reversed(previous) if m.role == "user"), None)
        query = rewritten or search_query(question, last_question)
        # The searched text, not the bare question: "and in India?" alone says too little.
        results = await search_chunks(db, rt, ctx, query, settings.hits_wanted)
        # When search indexes the opening line, the reranker has to read it too.
        read = results
        if settings.index_opening_chars:
            read = await with_openings(db, results, settings.index_opening_chars)
        try:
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
        sources = [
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
            )
            for i, h in enumerate(chosen)
        ]
        user_message_id = uuid.uuid4()
        await db.execute(
            text(
                "INSERT INTO messages (id, tenant_id, user_id, conversation_id, role, content)"
                " VALUES (:m, app_tenant(), app_user(), :c, 'user', :q)"
            ),
            {"m": user_message_id, "c": conversation_id, "q": question},
        )
        await db.execute(
            text("UPDATE conversations SET updated_at = now() WHERE id = :c"),
            {"c": conversation_id},
        )
    history, inherited = history_for_model(previous)
    return Prepared(
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        question=question,
        sources=sources,
        history=history,
        inherited=inherited,
        early_abstain=not _relevant(sources, settings.answer_min_similarity),
        usage_id=usage_id,
        rewrite=rewrite,
        in_full=rewritten if settings.answer_with_rewritten_question else None,
        model=limits.model,
        pricing=pricing_from(settings),
        prompt_chars=len(question)
        + sum(len(s.context or s.text) for s in sources)
        + sum(len(m.content) for m in history),
    )


async def _still_readable(db: AsyncSession, prep: "Prepared") -> bool:
    ids = sorted(
        {uuid.UUID(s.document_id) for s in prep.sources} | {doc for doc, _ in prep.inherited}
    )
    if not ids:
        return True
    count = (
        await db.execute(
            text(
                "SELECT count(*) FROM documents d WHERE d.id = ANY(:ids)"
                f" AND d.status = 'active' AND {acl_sql.CAN_READ}"
            ),
            {"ids": ids},
        )
    ).scalar_one()
    return int(count) == len(ids)


async def _save_answer(
    engine: AsyncEngine,
    ctx: RequestContext,
    prep: Prepared,
    *,
    content: str,
    status: str,
    record_sources: bool,
    cited: list[int],
    usage: Usage,
    started: float,
    model: str,
    require_access: bool,
    generated_chars: int = 0,
) -> tuple[uuid.UUID, str, str, bool]:
    """Save the assistant message. Returns (id, final status, final text, withheld)."""
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        withheld = False
        if require_access and record_sources and not await _still_readable(db, prep):
            # Access changed while the model was writing. Nothing it wrote is kept or shown.
            content, status, withheld = WITHHELD_TEXT, "cancelled", True
        message_id = uuid.uuid4()
        await db.execute(
            text(
                "INSERT INTO messages (id, tenant_id, user_id, conversation_id, role, content,"
                " status, model, prompt_version, prompt_tokens, completion_tokens, latency_ms)"
                " VALUES (:m, app_tenant(), app_user(), :c, 'assistant', :t, :s, :model, :pv,"
                " :pt, :ct, :ms)"
            ),
            {
                "m": message_id,
                "c": prep.conversation_id,
                "t": content,
                "s": status,
                "model": model,
                "pv": PROMPT_VERSION,
                "pt": usage.prompt_tokens,
                "ct": usage.completion_tokens,
                "ms": int((time.monotonic() - started) * 1000),
            },
        )
        if record_sources:
            for s in prep.sources:
                await db.execute(
                    text(
                        "INSERT INTO answer_sources (message_id, tenant_id, user_id, rank,"
                        " document_id, chunk_id, cited, score, similarity, inherited)"
                        " VALUES (:m, app_tenant(), app_user(), :r, :d, :ch, :ci, :sc, :si, false)"
                    ),
                    {
                        "m": message_id,
                        "r": s.n,
                        "d": uuid.UUID(s.document_id),
                        "ch": uuid.UUID(s.chunk_id),
                        "ci": s.n in cited,
                        "sc": s.score,
                        "si": s.similarity,
                    },
                )
            # Passages behind earlier turns the model was shown as history. They are checked
            # when this answer is read, but never displayed as its own citations.
            shown = {(uuid.UUID(s.document_id), uuid.UUID(s.chunk_id)) for s in prep.sources}
            extra = [ref for ref in prep.inherited if ref not in shown]
            for offset, (doc_id, chunk_id) in enumerate(extra, start=len(prep.sources) + 1):
                await db.execute(
                    text(
                        "INSERT INTO answer_sources (message_id, tenant_id, user_id, rank,"
                        " document_id, chunk_id, cited, inherited)"
                        " VALUES (:m, app_tenant(), app_user(), :r, :d, :ch, false, true)"
                    ),
                    {"m": message_id, "r": offset, "d": doc_id, "ch": chunk_id},
                )
        await db.execute(
            text("UPDATE conversations SET updated_at = now() WHERE id = :c"),
            {"c": prep.conversation_id},
        )
        if prep.usage_id is not None:
            # Tokens the provider did not report are estimated from text length and flagged.
            estimated = model != "none" and (
                usage.prompt_tokens is None or usage.completion_tokens is None
            )
            counted = Usage(
                usage.prompt_tokens
                if usage.prompt_tokens is not None
                else estimate_tokens(prep.prompt_chars if model != "none" else 0),
                usage.completion_tokens
                if usage.completion_tokens is not None
                else estimate_tokens(generated_chars),
                usage.cost,
            )
            cost, source = cost_of(prep.pricing, model, counted)
            if prep.rewrite is not None:
                rewrite_model, spent = prep.rewrite
                extra_cost, extra_source = cost_of(prep.pricing, rewrite_model, spent)
                counted = Usage(
                    (counted.prompt_tokens or 0) + (spent.prompt_tokens or 0),
                    (counted.completion_tokens or 0) + (spent.completion_tokens or 0),
                    counted.cost,
                )
                if model == "none":  # declined before answering: the rewrite is all it cost
                    cost, source = extra_cost, extra_source
                elif cost is not None:
                    cost = None if extra_cost is None else cost + extra_cost
                    source = source if extra_cost is not None else extra_source
            await finish(
                db,
                prep.usage_id,
                status=status,
                model=model,
                usage=counted,
                estimated=estimated,
                cost=cost,
                cost_source=source,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
    return message_id, status, content, withheld


def _done(
    message_id: uuid.UUID,
    status: str,
    content: str,
    prep: Prepared,
    cited: list[int],
    removed: int,
    withheld: bool,
    usage: Usage,
    started: float,
    model: str,
) -> Event:
    return {
        "event": "done",
        "data": {
            "message_id": message_id,
            "conversation_id": prep.conversation_id,
            "status": status,
            "text": content,
            "citations": [] if withheld else cited,
            "removed_citations": removed,
            "withheld": withheld,
            "model": model,
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "latency_ms": int((time.monotonic() - started) * 1000),
        },
    }


async def answer_events(
    engine: AsyncEngine,
    llm: LLM,
    ctx: RequestContext,
    prep: Prepared,
    *,
    mark_started: float | None = None,
) -> AsyncIterator[Event]:
    started = mark_started or time.monotonic()
    model = llm.model
    usage = Usage()
    yield {
        "event": "meta",
        "data": {
            "conversation_id": prep.conversation_id,
            "user_message_id": prep.user_message_id,
            "prompt_version": PROMPT_VERSION,
            "model": model,
        },
    }
    if prep.early_abstain:
        # Nothing relevant was found, so the model is not asked. Same wording whether the
        # documents do not exist or the caller cannot see them.
        mid, status, content, w = await _save_answer(
            engine,
            ctx,
            prep,
            content=ABSTAIN_TEXT,
            status="abstained",
            record_sources=False,
            cited=[],
            usage=usage,
            started=started,
            model="none",
            require_access=False,
        )
        yield _done(mid, status, content, prep, [], 0, w, usage, started, model)
        return
    yield {"event": "sources", "data": {"sources": [source_event(s) for s in prep.sources]}}
    yield {"event": "status", "data": {"state": "generating"}}

    parts: list[str] = []
    held = True  # the first few characters are held back so a bare NO_ANSWER is never shown
    suppress = False
    finished = False
    try:
        try:
            async for item in llm.stream(
                build_messages(prep.question, prep.sources, prep.history, prep.in_full)
            ):
                if isinstance(item, Usage):
                    usage = item
                    continue
                parts.append(item)
                if held:
                    so_far = "".join(parts).lstrip()
                    if len(so_far) < len(NO_ANSWER) + 1:
                        continue
                    held = False
                    if so_far.upper().startswith(NO_ANSWER):
                        suppress = True
                        continue
                    yield {"event": "delta", "data": {"text": "".join(parts)}}
                elif not suppress:
                    yield {"event": "delta", "data": {"text": item}}
        except LLMError as exc:
            log.warning("llm_failed", code=exc.code)
            mid, _s, _c, _w = await _save_answer(
                engine,
                ctx,
                prep,
                content=FAILED_TEXT,
                status="failed",
                record_sources=True,
                cited=[],
                usage=usage,
                started=started,
                model=model,
                require_access=False,
                generated_chars=sum(map(len, parts)),
            )
            finished = True
            yield {
                "event": "error",
                "data": {"code": exc.code, "message": exc.message, "message_id": mid},
            }
            return
        raw = "".join(parts)
        cited: list[int]
        checked = check(raw, len(prep.sources))
        if checked.abstained:
            content, status, cited = ABSTAIN_TEXT, "abstained", []
        elif not raw.strip():
            content, status, cited = FAILED_TEXT, "failed", []
        else:
            content, cited = checked.text, checked.cited
            # An answer with no valid citation is kept but never presented as grounded.
            status = "complete" if cited else "ungrounded"
        mid, status, content, withheld = await _save_answer(
            engine,
            ctx,
            prep,
            content=content,
            status=status,
            record_sources=True,
            cited=cited,
            usage=usage,
            started=started,
            model=model,
            require_access=True,
            generated_chars=len(raw),
        )
        finished = True
        yield _done(
            mid, status, content, prep, cited, checked.removed, withheld, usage, started, model
        )
    finally:
        if not finished:
            # The caller went away (or the task was cancelled). Record that, then let it end.
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(
                    _save_answer(
                        engine,
                        ctx,
                        prep,
                        content=STOPPED_TEXT,
                        status="cancelled",
                        record_sources=True,
                        cited=[],
                        usage=usage,
                        started=started,
                        model=model,
                        require_access=False,
                        generated_chars=sum(map(len, parts)),
                    )
                )


async def prepare_and_stream(
    engine: AsyncEngine,
    rt: Runtime,
    settings: Settings,
    ctx: RequestContext,
    question: str,
    conversation_id: uuid.UUID | None,
) -> tuple[Prepared, AsyncIterator[Event]]:
    started = time.monotonic()
    prep = await prepare(engine, rt, settings, ctx, question, conversation_id)
    return prep, answer_events(engine, rt.llm_for(prep.model), ctx, prep, mark_started=started)
