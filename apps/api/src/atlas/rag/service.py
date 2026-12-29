"""Answering a question: retrieve, generate, validate, save.

Three steps, and no database connection is held while the model runs (ADR 0012):
  A. authorize, retrieve and save the question           (one transaction)
  .  generate                                            (no connection)
  B. recheck access to the sources, save the answer      (a new transaction)
Events are plain dicts so the same flow serves the streaming and the one-shot endpoint.
"""

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.audit import audit_in, audit_separately
from atlas.auth.deps import RequestContext
from atlas.authz import documents as acl_sql
from atlas.authz.membership import may_read_content
from atlas.authz.policy import can_read_content_by_role
from atlas.config import Settings
from atlas.db.session import request_session
from atlas.errors import ProblemError, forbidden, not_found
from atlas.ingestion.parsers import locator_label
from atlas.ingestion.runtime import Runtime
from atlas.observability.spans import traced_stream
from atlas.rag import certified, gaps
from atlas.rag import scope as scoping
from atlas.rag.citations import check, is_abstention
from atlas.rag.history import history_for_model, load_messages
from atlas.rag.llm import LLM, LLMError, Usage
from atlas.rag.prompt import (
    ABSTAIN_TEXT,
    NO_ANSWER,
    PROMPT_VERSION,
    RESEARCH_PROMPT_VERSION,
    WITHHELD_TEXT,
    Source,
    build_messages,
)
from atlas.rag.query import search_query
from atlas.rag.research import ANSWER_BUDGET, Outcome, Step, research
from atlas.rag.research import Limits as ResearchLimits
from atlas.rag.retrieve import retrieve
from atlas.rag.rewrite import rewrite_query
from atlas.rag.tools import AccessLost, Toolbox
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
    strong_model,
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
    # (document id, chunk id) behind what the model was shown without it being a source of this
    # answer: earlier turns, and in research mode everything gathered and not used.
    inherited: list[tuple[uuid.UUID, uuid.UUID | None]]
    early_abstain: bool
    usage_id: uuid.UUID | None = None
    model: str | None = None  # the workspace's chosen model, if it set one
    strong: str | None = None  # the model asked next if that one says it can't answer
    pricing: Pricing = field(default_factory=Pricing)
    prompt_chars: int = 0
    rewrite: tuple[str, Usage] | None = None  # model and usage of the follow-up rewrite
    in_full: str | None = None  # the rewritten question, when the model is shown it
    research: ResearchLimits | None = None  # set when this question is researched
    toolbox: Toolbox | None = None
    similarity_floor: float = 0.0
    notes: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    spend: list[tuple[str, Usage]] = field(default_factory=list)  # research's own model calls
    spend_estimated: bool = False  # one of them never said what it used
    gathered: bool = False
    certified: "Served | None" = None  # set when a certified answer answers this question
    gap: gaps.Candidate | None = None  # kept as an unanswered question if the answer abstains

    @property
    def mode(self) -> str:
        return "research" if self.research else "normal"

    @property
    def prompt_version(self) -> str:
        return RESEARCH_PROMPT_VERSION if self.research else PROMPT_VERSION


@dataclass(frozen=True)
class Served:
    """A certified answer that was served, already saved."""

    message_id: uuid.UUID
    match: certified.Match
    cited: list[int]

    def badge(self) -> dict[str, Any]:
        return {"id": self.match.id, "by": self.match.by, "at": self.match.at}


class _NoLongerServableError(Exception):
    """A certified answer stopped being servable while it was being served. Raised so that the
    transaction, with its usage row, is rolled back."""


async def _serve_certified(
    db: AsyncSession,
    ctx: RequestContext,
    question: str,
    scope: scoping.Scope | None,
    limits: Limits,
) -> Prepared | None:
    """Answers from a certified answer when exactly one fits these words, saving the question,
    the answer and its sources in this transaction. No model is called."""
    started = time.monotonic()
    within = None if scope is None else set(await scoping.documents(db, scope))
    found = await certified.match(db, question, within)
    if found is None:
        return None
    usage_id = await reserve(db, limits, "certified")
    # The limit check can wait behind the same person's other question, long enough for access
    # to be taken away or the answer to be withdrawn, so both are looked at again.
    within = None if scope is None else set(await scoping.documents(db, scope))
    again = await certified.match(db, question, within)
    if again is None or again.id != found.id or not await may_read_content(db):
        raise _NoLongerServableError
    conversation_id, user_message_id, message_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO conversations (id, tenant_id, user_id, title)"
            " VALUES (:c, app_tenant(), app_user(), :t)"
        ),
        {"c": conversation_id, "t": _title(question)},
    )
    await db.execute(
        text(
            "INSERT INTO messages (id, tenant_id, user_id, conversation_id, role, content,"
            " scope) VALUES (:m, app_tenant(), app_user(), :c, 'user', :q, CAST(:scope AS jsonb))"
        ),
        {
            "m": user_message_id,
            "c": conversation_id,
            "q": question,
            "scope": None if scope is None else json.dumps(scope.as_json()),
        },
    )
    await db.execute(
        text(
            "INSERT INTO messages (id, tenant_id, user_id, conversation_id, role, content,"
            " status, model, certified_id) VALUES (:m, app_tenant(), app_user(), :c,"
            " 'assistant', :t, 'complete', 'none', :cert)"
        ),
        {"m": message_id, "c": conversation_id, "t": found.content, "cert": found.id},
    )
    await db.execute(
        text(
            "INSERT INTO answer_sources (message_id, tenant_id, user_id, rank, document_id,"
            " chunk_id, cited, score, similarity, inherited)"
            " SELECT :m, app_tenant(), app_user(), rank, document_id, chunk_id, cited, score,"
            " similarity, inherited FROM certified_sources WHERE certified_id = :cert"
        ),
        {"m": message_id, "cert": found.id},
    )
    rows = (
        await db.execute(
            text(
                "SELECT s.rank, s.document_id, s.chunk_id, s.cited, d.title, c.section, c.page,"
                " c.text, v.mime_type, s.similarity FROM certified_sources s"
                " JOIN documents d ON d.id = s.document_id AND d.tenant_id = s.tenant_id"
                " JOIN chunks c ON c.id = s.chunk_id AND c.tenant_id = s.tenant_id"
                " JOIN document_versions v ON v.id = c.version_id AND v.tenant_id = c.tenant_id"
                " WHERE s.certified_id = :cert AND NOT s.inherited ORDER BY s.rank"
            ),
            {"cert": found.id},
        )
    ).all()
    sources = [
        Source(
            n=r[0],
            chunk_id=str(r[2]),
            document_id=str(r[1]),
            title=r[4],
            section=r[5],
            page=r[6],
            text=r[7],
            score=0.0,
            similarity=r[9],
            locator=locator_label(r[8]),
        )
        for r in rows
    ]
    await finish(
        db,
        usage_id,
        status="complete",
        model="none",
        usage=Usage(0, 0, 0.0),
        estimated=False,
        cost=0.0,
        cost_source="local",
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    return Prepared(
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        question=question,
        sources=sources,
        history=[],
        inherited=[],
        early_abstain=False,
        certified=Served(message_id, found, [r[0] for r in rows if r[3]]),
    )


async def research_allowance(db: AsyncSession, settings: Settings) -> ResearchLimits | None:
    """The limits for one researched question, or None when the mode is not available here."""
    if not settings.research_enabled:
        return None
    row = (
        await db.execute(
            text(
                "SELECT research_enabled, research_max_calls, research_max_seconds,"
                " research_max_tokens FROM tenant_settings WHERE tenant_id = app_tenant()"
            )
        )
    ).first()
    if row is None or not row[0]:
        return None
    window = settings.llm_num_ctx if settings.llm_provider == "ollama" else None
    return ResearchLimits(
        calls=min(row[1], settings.research_ceiling_calls),
        seconds=min(row[2], settings.research_ceiling_seconds),
        tokens=min(row[3], settings.research_ceiling_tokens),
        window=window,
        answer_budget=ANSWER_BUDGET
        if window is None
        else max(1000, min(ANSWER_BUDGET, window - settings.llm_max_tokens - 2000)),
    )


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
        "locator": s.locator,
        "text": s.text,
        "context": s.context,
        "similarity": s.similarity,
        "review_overdue": s.review_overdue,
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
    mode: str = "normal",
    scope: scoping.Scope | None = None,
    skip_certified: bool = False,
) -> Prepared:
    if not can_read_content_by_role(ctx.role):
        raise forbidden("Your role cannot ask questions about document content.")
    if scope is not None:
        # Before anything costs money: a scope the caller can't use ends the request here.
        try:
            async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
                await scoping.check(db, ctx, scope)
        except ProblemError as exc:
            if exc.audit:  # this session is its own, so `get_db` doesn't record it
                await audit_separately(
                    engine,
                    tenant_id=ctx.tenant_id,
                    actor_id=ctx.user_id,
                    action="access.denied",
                    resource_type="document",
                    resource_id=str(scope.document_id),
                    correlation_id=ctx.request_id,
                    detail={"route": "answers", "status": exc.status},
                )
            raise
    if conversation_id is None and mode == "normal" and not skip_certified:
        served = None
        with contextlib.suppress(_NoLongerServableError):
            async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
                served = await _serve_certified(db, ctx, question, scope, await load_limits(db))
        if served is not None:
            return served
    rewritten, rewrite = await _rewritten(engine, rt, settings, ctx, question, conversation_id)
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        # First thing: the limit check. A refusal rolls this transaction back, so a rejected
        # question leaves no conversation or message behind.
        limits: Limits = await load_limits(db)
        allowance = None
        if mode == "research":
            allowance = await research_allowance(db, settings)
            if allowance is None:
                raise ProblemError(
                    403,
                    "research_off",
                    "Research is off",
                    "Research mode isn't turned on for this workspace.",
                )
        usage_id = await reserve(db, limits, "research" if allowance else "answer")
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
        sources = await retrieve(db, rt, ctx, query, settings, scope)
        allowed = None if scope is None else set(await scoping.documents(db, scope))
        replaced = set(await scoping.replaced(db, scope))
        user_message_id = uuid.uuid4()
        await db.execute(
            text(
                "INSERT INTO messages (id, tenant_id, user_id, conversation_id, role, content,"
                " scope) VALUES (:m, app_tenant(), app_user(), :c, 'user', :q,"
                " CAST(:scope AS jsonb))"
            ),
            {
                "m": user_message_id,
                "c": conversation_id,
                "q": question,
                "scope": None if scope is None else json.dumps(scope.as_json()),
            },
        )
        await db.execute(
            text("UPDATE conversations SET updated_at = now() WHERE id = :c"),
            {"c": conversation_id},
        )
    history, inherited = history_for_model(previous, allowed, replaced, skip_certified)
    return Prepared(
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        question=question,
        sources=sources,
        history=history,
        inherited=inherited,
        # A chain often starts with a weak first search, so research is judged after gathering.
        early_abstain=allowance is None and not _relevant(sources, settings.answer_min_similarity),
        similarity_floor=settings.answer_min_similarity,
        research=allowance,
        toolbox=Toolbox(engine, rt, ctx, settings, scope) if allowance else None,
        usage_id=usage_id,
        rewrite=rewrite,
        in_full=rewritten if settings.answer_with_rewritten_question else None,
        model=limits.model,
        strong=strong_model(settings) if limits.retry_refusals and allowance is None else None,
        pricing=pricing_from(settings),
        prompt_chars=len(question)
        + sum(len(s.context or s.text) for s in sources)
        + sum(len(m.content) for m in history),
    )


async def _still_readable(db: AsyncSession, prep: "Prepared") -> bool:
    if not await may_read_content(db):
        return False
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
    lost: bool = False,
) -> tuple[uuid.UUID, str, str, bool]:
    """Save the assistant message. Returns (id, final status, final text, withheld)."""
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        withheld = lost  # already known to have lost their place
        if lost:
            content, status = WITHHELD_TEXT, "cancelled"
        elif require_access and record_sources and not await _still_readable(db, prep):
            # Access changed while the model was writing. Nothing it wrote is kept or shown.
            content, status, withheld = WITHHELD_TEXT, "cancelled", True
        message_id = uuid.uuid4()
        await db.execute(
            text(
                "INSERT INTO messages (id, tenant_id, user_id, conversation_id, role, content,"
                " status, model, prompt_version, prompt_tokens, completion_tokens, latency_ms,"
                " mode, trace) VALUES (:m, app_tenant(), app_user(), :c, 'assistant', :t, :s,"
                " :model, :pv, :pt, :ct, :ms, :mode, CAST(:trace AS jsonb))"
            ),
            {
                "m": message_id,
                "c": prep.conversation_id,
                "t": content,
                "s": status,
                "model": model,
                "pv": prep.prompt_version,
                "pt": _total(prep, usage).prompt_tokens,
                "ct": _total(prep, usage).completion_tokens,
                "ms": int((time.monotonic() - started) * 1000),
                "mode": prep.mode,
                # A discarded answer keeps no trace: it would reappear if access came back.
                "trace": json.dumps(prep.trace) if prep.trace and not withheld else None,
            },
        )
        if status == "abstained" and prep.gap is not None and not lost:
            await gaps.record(db, prep.question, prep.gap)
        if prep.research is not None:
            await audit_in(
                db,
                tenant_id=ctx.tenant_id,
                actor_id=ctx.user_id,
                action="answer.research",
                resource_type="message",
                resource_id=str(message_id),
                correlation_id=ctx.request_id,
                detail={"steps": len(prep.trace), "status": status},  # no question, no text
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
            estimated = prep.spend_estimated or (
                model != "none" and (usage.prompt_tokens is None or usage.completion_tokens is None)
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
            # The answer's own cost, then every other model call the question made. One unknown
            # figure makes the total unknown.
            cost: float | None = 0.0
            source = ""
            if model != "none":
                cost, source = cost_of(prep.pricing, model, counted)
            others = [*([prep.rewrite] if prep.rewrite else []), *prep.spend]
            for spent_model, spent in others:
                extra_cost, extra_source = cost_of(prep.pricing, spent_model, spent)
                counted = Usage(
                    (counted.prompt_tokens or 0) + (spent.prompt_tokens or 0),
                    (counted.completion_tokens or 0) + (spent.completion_tokens or 0),
                    counted.cost,
                )
                if cost is None:
                    continue
                if extra_cost is None:
                    cost, source = None, extra_source
                else:
                    cost, source = cost + extra_cost, source or extra_source
            source = source or "local"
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


def _total(prep: Prepared, answer: Usage) -> Usage:
    """The answer's tokens with research's. Unknown stays unknown only if nothing is known."""
    if not prep.spend:
        return answer
    return Usage(
        (answer.prompt_tokens or 0) + sum(u.prompt_tokens or 0 for _, u in prep.spend),
        (answer.completion_tokens or 0) + sum(u.completion_tokens or 0 for _, u in prep.spend),
    )


def _keep_first(prep: Prepared, second: str, spent: Usage, parts: list[str]) -> Usage:
    """The second model failed, so the first one's refusal stands. Counts the failed call, which
    may still be billed, and gives back the first call's usage."""
    first = prep.spend.pop()[1]
    if spent.prompt_tokens is None or spent.completion_tokens is None:
        prep.spend_estimated = True
    prep.spend.append(
        (
            second,
            Usage(
                spent.prompt_tokens
                if spent.prompt_tokens is not None
                else estimate_tokens(prep.prompt_chars),
                spent.completion_tokens
                if spent.completion_tokens is not None
                else estimate_tokens(sum(map(len, parts))),
                spent.cost,
            ),
        )
    )
    return first


def _step(step: Step) -> dict[str, Any]:
    return {"tool": step.tool, "detail": step.detail, "found": step.found}


def _take(prep: Prepared, outcome: Outcome, model: str) -> None:
    """Moves what research gathered into the question. Done once, however research ended."""
    if prep.research is None or prep.gathered:
        return
    prep.gathered = True
    prep.sources = outcome.passages or prep.sources
    seen = [(uuid.UUID(s.document_id), uuid.UUID(s.chunk_id)) for s in outcome.seen]
    listed: list[tuple[uuid.UUID, uuid.UUID | None]] = [
        (uuid.UUID(d), None) for d in outcome.listed
    ]
    # Recorded as hidden sources, so the answer and its trace are withheld if the reader loses
    # any of them, used or not.
    prep.inherited = list(dict.fromkeys([*prep.inherited, *seen, *listed]))
    numbers = {s.chunk_id: s.n for s in prep.sources}
    prep.trace = [
        {**_step(s), "n": numbers.get(s.chunk_id) if s.chunk_id else None} for s in outcome.trace
    ]
    prep.notes = outcome.notes
    if outcome.prompt_tokens:
        spent = Usage(outcome.prompt_tokens, outcome.completion_tokens, outcome.cost)
        prep.spend.append((model, spent))
        prep.spend_estimated = outcome.estimated
    prep.prompt_chars = (
        len(prep.question)
        + sum(len(s.context or s.text) for s in prep.sources)
        + sum(len(m.content) for m in prep.history)
    )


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
    total = _total(prep, usage)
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
            "prompt_tokens": total.prompt_tokens,
            "completion_tokens": total.completion_tokens,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "mode": prep.mode,
            "trace": [] if withheld else prep.trace,
            "certified": None if prep.certified is None else prep.certified.badge(),
        },
    }


async def answer_events(
    engine: AsyncEngine,
    llm: LLM,
    ctx: RequestContext,
    prep: Prepared,
    *,
    mark_started: float | None = None,
    second: LLM | None = None,
) -> AsyncIterator[Event]:
    """`second` is asked once, before anything is shown, if `llm` says it can't answer."""
    started = mark_started or time.monotonic()
    model = llm.model
    usage = Usage()
    yield {
        "event": "meta",
        "data": {
            "conversation_id": prep.conversation_id,
            "user_message_id": prep.user_message_id,
            "prompt_version": prep.prompt_version,
            "model": model,
            "mode": prep.mode,
        },
    }
    if prep.certified is not None:
        served = prep.certified
        yield {"event": "sources", "data": {"sources": [source_event(s) for s in prep.sources]}}
        yield _done(
            served.message_id,
            "complete",
            served.match.content,
            prep,
            served.cited,
            0,
            False,
            Usage(0, 0, 0.0),
            started,
            "none",
        )
        return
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
    outcome = Outcome()
    parts: list[str] = []
    held = True  # the first few characters are held back so a bare NO_ANSWER is never shown
    suppress = False
    finished = False
    asked = False  # whether a model has been asked to write the answer
    try:
        if prep.research is not None:
            assert prep.toolbox is not None
            yield {"event": "status", "data": {"state": "researching"}}
            steps = research(
                llm,
                prep.toolbox,
                prep.question,
                prep.history,
                prep.sources,
                prep.research,
                outcome,
            )
            lost = False
            async with contextlib.aclosing(steps):
                try:
                    async for step in steps:
                        yield {"event": "step", "data": _step(step)}
                except AccessLost:
                    lost = True
            _take(prep, outcome, model)
            if not lost:
                # Gathering takes long enough for access to change, so it is checked again
                # before any passage is shown or sent to the model that writes the answer.
                async with request_session(
                    engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id
                ) as db:
                    lost = not await _still_readable(db, prep)
            relevant = not lost and _relevant(prep.sources, prep.similarity_floor)
            if not relevant:
                # Nothing to answer from, or no right to it any more. What was seen is still
                # recorded, because the trace came from it.
                prep.inherited = list(
                    dict.fromkeys(
                        [
                            *prep.inherited,
                            *(
                                (uuid.UUID(s.document_id), uuid.UUID(s.chunk_id))
                                for s in prep.sources
                            ),
                        ]
                    )
                )
                prep.sources = []
                prep.trace = [{**s, "n": None} for s in prep.trace]  # no sources are shown
                nothing = Usage(0, 0, 0.0)
                mid, status, content, w = await _save_answer(
                    engine,
                    ctx,
                    prep,
                    content=ABSTAIN_TEXT,
                    status="abstained",
                    record_sources=True,
                    cited=[],
                    usage=nothing,
                    started=started,
                    model=model,
                    require_access=True,
                    lost=lost,
                )
                finished = True
                yield _done(mid, status, content, prep, [], 0, w, nothing, started, model)
                return
        yield {"event": "sources", "data": {"sources": [source_event(s) for s in prep.sources]}}
        yield {"event": "status", "data": {"state": "generating"}}
        asked = True
        messages = build_messages(
            prep.question,
            prep.sources,
            prep.history,
            prep.in_full,
            notes=prep.notes,
            research=prep.research is not None,
        )
        writer: LLM = llm
        other = second if second is not None and second.model != llm.model else None
        while True:
            try:
                async for item in traced_stream(writer, messages):
                    if isinstance(item, Usage):
                        usage = item
                        continue
                    if not isinstance(item, str):
                        continue  # no tools are offered here
                    parts.append(item)
                    if held:
                        so_far = "".join(parts)
                        if len(so_far.strip().lstrip("`*_ .")) < len(NO_ANSWER) + 1:
                            continue
                        held = False
                        if is_abstention(so_far):
                            suppress = True
                            continue
                        yield {"event": "delta", "data": {"text": so_far}}
                    elif not suppress:
                        yield {"event": "delta", "data": {"text": item}}
            except LLMError as exc:
                log.warning("llm_failed", code=exc.code)
                if writer is not llm:
                    # The first model did answer, that it couldn't. That answer stands.
                    usage = _keep_first(prep, model, usage, parts)
                    model, writer, parts = llm.model, llm, [NO_ANSWER]
                    break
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
            reply = "".join(parts)
            if writer is not llm and not reply.strip():  # the second model said nothing at all
                usage = _keep_first(prep, model, usage, parts)
                model, writer, parts = llm.model, llm, [NO_ANSWER]
                break
            if other is None or writer is other or not is_abstention(reply):
                break
            # Asking again sends the passages to a second model, so access is checked again.
            async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
                if not await _still_readable(db, prep):
                    break  # saved below, where the same check withholds it
            if usage.prompt_tokens is None or usage.completion_tokens is None:
                prep.spend_estimated = True
            first = Usage(
                usage.prompt_tokens
                if usage.prompt_tokens is not None
                else estimate_tokens(prep.prompt_chars),
                usage.completion_tokens
                if usage.completion_tokens is not None
                else estimate_tokens(len(reply)),
                usage.cost,
            )
            prep.spend.append((llm.model, first))
            writer, model, usage = other, other.model, Usage()
            parts, held, suppress = [], True, False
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
            _take(prep, outcome, model)
            if prep.research is not None and not asked:
                usage = Usage(0, 0, 0.0)  # stopped while gathering: no answer to charge for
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
    mode: str = "normal",
    scope: scoping.Scope | None = None,
    skip_certified: bool = False,
    gap_notice: bool = False,
) -> tuple[Prepared, AsyncIterator[Event]]:
    started = time.monotonic()
    prep = await prepare(
        engine, rt, settings, ctx, question, conversation_id, mode, scope, skip_certified
    )
    # A scoped question says little about the library, and a follow-up often means nothing on
    # its own, so only a first question over everything is ever a candidate.
    if gap_notice and conversation_id is None and scope is None and prep.certified is None:
        async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
            wanted = await gaps.collecting(db)
        if wanted:
            vector = await rt.embedder.embed_query(question)
            prep.gap = gaps.Candidate(vector, rt.embedder.model_id)
    second = None if prep.strong is None else rt.llm_for(prep.strong)
    return prep, answer_events(
        engine, rt.llm_for(prep.model), ctx, prep, mark_started=started, second=second
    )
