"""Questions and answers, conversation history, and opening a cited passage."""

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas import holds
from atlas.api.pagination import decode_cursor, encode_cursor
from atlas.api.v1.ingest import get_runtime
from atlas.auth.deps import DB, RequestContext, get_context, get_engine
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_read_content_by_role
from atlas.config import Settings, get_settings
from atlas.errors import ProblemError, not_found
from atlas.ingestion.parsers import locator_label
from atlas.ingestion.runtime import Runtime
from atlas.rag import certified, gaps, reports
from atlas.rag import scope as scoping
from atlas.rag.history import load_messages
from atlas.rag.service import Event, prepare_and_stream, research_allowance
from atlas.rag.surroundings import is_table

log = structlog.get_logger()
router = APIRouter(tags=["answers"])
HEARTBEAT_SECONDS = 10.0


class AnswerIn(BaseModel):
    # A misplaced scope field must not be dropped and read as "everything".
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: uuid.UUID | None = None
    # "research" searches several times before answering. It has to be turned on for the workspace.
    mode: Literal["normal", "research"] = "normal"
    # Collections or one document to answer from. Left out, everything the caller can read.
    scope: scoping.ScopeIn | None = None

    _not_null = field_validator("scope", mode="before")(scoping.refuse_null)

    # Ask the model even where a certified answer fits these words.
    skip_certified: bool = False
    # The asking page had the notice about unanswered questions on screen. Without it the
    # question is never kept, so a page opened before the workspace started collecting shares
    # nothing.
    gap_notice: bool = False

    def chosen(self) -> scoping.Scope | None:
        return None if self.scope is None else self.scope.to_scope()


class StepOut(BaseModel):
    tool: str  # search, read_more, list_documents, calculate, limit or failed
    detail: str
    found: int | None = None
    n: int | None = None  # the source a step was about, when it is among the sources


class OptionsOut(BaseModel):
    research: bool  # whether research mode can be asked for here
    collect_gaps: bool = False  # the page must then show the notice before sending


class SourceOut(BaseModel):
    n: int
    document_id: uuid.UUID
    chunk_id: uuid.UUID
    title: str
    section: str | None
    page: int | None
    text: str | None
    similarity: float | None
    cited: bool = False
    # What the model read for this source, when more than `text`. Not kept with the history.
    context: str | None = None
    # What `page` means for this file: page, slide, sheet, table, email, file or section.
    locator: str = "section"
    review_overdue: bool = False


class CertifiedBadge(BaseModel):
    id: uuid.UUID
    by: str | None  # None when the person who certified it has left
    at: datetime


class CertifiedState(BaseModel):
    """On a saved answer that was certified when it was given."""

    current: bool  # False once it was withdrawn or changed, or needs review
    by: str | None = None
    at: datetime | None = None


class AnswerOut(BaseModel):
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    status: str
    text: str
    citations: list[int]
    withheld: bool
    model: str
    prompt_version: str | None = None
    latency_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    sources: list[SourceOut]
    mode: str = "normal"
    trace: list[StepOut] = []
    certified: CertifiedBadge | None = None


def _sse(event: Event) -> bytes:
    data = json.dumps(event["data"], default=str, ensure_ascii=False)
    return f"event: {event['event']}\ndata: {data}\n\n".encode()


async def _shutdown(pending: "asyncio.Task[Event] | None", events: AsyncIterator[Event]) -> None:
    """Stop the reader task and wait for it to finish before closing the generator.

    Closing a generator that another task is still running raises "already running", and the
    cleanup inside the generator (saving the answer as cancelled) would be skipped.
    """
    if pending is not None and not pending.done():
        pending.cancel()
        await asyncio.wait({pending})
    aclose = getattr(events, "aclose", None)
    if aclose is not None:
        await aclose()


async def _with_heartbeat(events: AsyncIterator[Event]) -> AsyncIterator[bytes]:
    """Send a comment line while the model is silent, so proxies keep the connection open."""
    pending: asyncio.Task[Event] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(events.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=HEARTBEAT_SECONDS)
            if not done:
                yield b": keep-alive\n\n"
                continue
            try:
                event = pending.result()
            except StopAsyncIteration:
                pending = None
                return
            pending = None
            yield _sse(event)
    finally:
        # The client may already be gone and this task may itself be cancelled, so the cleanup
        # runs in its own task that cancellation of this one cannot interrupt.
        cleanup = asyncio.ensure_future(_shutdown(pending, events))
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(cleanup)


@router.get("/answers/options", response_model=OptionsOut)
async def answer_options(
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    settings: Settings = Depends(get_settings),
) -> OptionsOut:
    allowed = can_read_content_by_role(ctx.role)
    return OptionsOut(
        research=allowed and await research_allowance(db, settings) is not None,
        collect_gaps=allowed and await gaps.collecting(db),
    )


@router.post("/answers/stream")
async def answer_stream(
    body: AnswerIn,
    ctx: RequestContext = Depends(get_context),
    engine: AsyncEngine = Depends(get_engine),
    rt: Runtime = Depends(get_runtime),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    # Access, workspace and conversation checks all happen here, before the stream opens, so
    # they return proper status codes. Once it opens, problems arrive as `error` events.
    _prep, events = await prepare_and_stream(
        engine,
        rt,
        settings,
        ctx,
        body.question,
        body.conversation_id,
        body.mode,
        body.chosen(),
        body.skip_certified,
        body.gap_notice,
    )
    return StreamingResponse(
        _with_heartbeat(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/answers", response_model=AnswerOut)
async def answer(
    body: AnswerIn,
    ctx: RequestContext = Depends(get_context),
    engine: AsyncEngine = Depends(get_engine),
    rt: Runtime = Depends(get_runtime),
    settings: Settings = Depends(get_settings),
) -> AnswerOut:
    prep, events = await prepare_and_stream(
        engine,
        rt,
        settings,
        ctx,
        body.question,
        body.conversation_id,
        body.mode,
        body.chosen(),
        body.skip_certified,
        body.gap_notice,
    )
    sources: list[dict[str, Any]] = []
    done: dict[str, Any] | None = None
    prompt_version: str | None = None
    async for event in events:
        if event["event"] == "meta":
            prompt_version = event["data"]["prompt_version"]
        elif event["event"] == "sources":
            sources = event["data"]["sources"]
        elif event["event"] == "error":
            raise ProblemError(
                503, event["data"]["code"], "Answer unavailable", event["data"]["message"]
            )
        elif event["event"] == "done":
            done = event["data"]
    assert done is not None
    cited = set(done["citations"])
    shown = [] if done["withheld"] or done["status"] == "abstained" else sources
    return AnswerOut(
        conversation_id=prep.conversation_id,
        message_id=done["message_id"],
        status=done["status"],
        text=done["text"],
        citations=done["citations"],
        withheld=done["withheld"],
        model=done["model"],
        prompt_version=prompt_version,
        latency_ms=done["latency_ms"],
        prompt_tokens=done["prompt_tokens"],
        completion_tokens=done["completion_tokens"],
        sources=[SourceOut(**{**s, "cited": s["n"] in cited}) for s in shown],
        mode=done.get("mode", "normal"),
        trace=done.get("trace", []),
        certified=done.get("certified"),
    )


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationPage(BaseModel):
    items: list[ConversationOut]
    next_cursor: str | None


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    status: str
    created_at: datetime
    withheld: bool
    sources: list[SourceOut]
    feedback: int | None = None  # this person's rating of the answer: 1, -1 or none
    mode: str = "normal"
    trace: list[StepOut] = []
    # On a question that was limited: what to, with the names the reader may see now.
    scope: scoping.ScopeOut | None = None
    certified: CertifiedState | None = None


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.get("/conversations", response_model=ConversationPage)
async def list_conversations(
    limit: int = Query(30, ge=1, le=100),
    cursor: str | None = None,
    db: AsyncSession = DB,
) -> ConversationPage:
    after = decode_cursor(cursor)
    params: dict[str, Any] = {"n": limit + 1}
    cond = ""
    if after:
        cond = " WHERE (updated_at, id) < (:ts, :cid)"
        params.update(ts=after[0], cid=after[1])
    rows = (
        await db.execute(
            text(
                "SELECT id, title, created_at, updated_at FROM conversations"
                f"{cond} ORDER BY updated_at DESC, id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    items = [ConversationOut(id=r[0], title=r[1], created_at=r[2], updated_at=r[3]) for r in rows]
    nxt = (
        encode_cursor(items[limit - 1].updated_at, items[limit - 1].id)
        if len(items) > limit
        else None
    )
    return ConversationPage(items=items[:limit], next_cursor=nxt)


async def _conversation(db: AsyncSession, conversation_id: uuid.UUID) -> ConversationOut:
    row = (
        await db.execute(
            text("SELECT id, title, created_at, updated_at FROM conversations WHERE id = :c"),
            {"c": conversation_id},
        )
    ).first()
    if row is None:
        raise not_found("conversation")
    return ConversationOut(id=row[0], title=row[1], created_at=row[2], updated_at=row[3])


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> ConversationDetail:
    base = await _conversation(db, conversation_id)
    messages = await load_messages(db, ctx, conversation_id)
    rated = {
        r[0]: r[1]
        for r in (
            await db.execute(
                text(
                    "SELECT f.message_id, f.rating FROM message_feedback f JOIN messages m"
                    " ON m.id = f.message_id WHERE m.conversation_id = :c"
                    " AND f.user_id = app_user()"
                ),
                {"c": conversation_id},
            )
        ).all()
    }
    scopes = await scoping.labels(db, ctx, [m.scope for m in messages])
    badges = await certified.labels(
        db, [m.certified_id for m in messages if m.certified_id and not m.withheld]
    )
    return ConversationDetail(
        **base.model_dump(),
        messages=[
            MessageOut(
                id=m.id,
                role=m.role,
                content=m.content,
                status=m.status,
                created_at=m.created_at,
                withheld=m.withheld,
                feedback=rated.get(m.id),
                mode=m.mode,
                trace=[StepOut(**step) for step in m.trace],
                scope=scope,
                certified=None
                if m.certified_id is None or m.withheld
                else CertifiedState(current=True, **badges[m.certified_id])
                if m.certified_id in badges
                else CertifiedState(current=False),
                sources=[
                    SourceOut(
                        n=s.rank,
                        document_id=s.document_id,
                        chunk_id=s.chunk_id,
                        title=s.title,
                        section=s.section,
                        page=s.page,
                        text=s.text,
                        similarity=s.similarity,
                        cited=s.cited,
                        locator=s.locator,
                        review_overdue=s.review_overdue,
                    )
                    for s in m.sources
                ],
            )
            for m, scope in zip(messages, scopes, strict=True)
        ],
    )


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    conversation_id: uuid.UUID, body: RenameIn, db: AsyncSession = DB
) -> ConversationOut:
    await _conversation(db, conversation_id)
    title = " ".join(body.title.split())
    if not title:
        raise ProblemError(422, "invalid_title", "Invalid title", "Give the conversation a name.")
    await db.execute(
        text("UPDATE conversations SET title = :t WHERE id = :c"),
        {"t": title, "c": conversation_id},
    )
    return await _conversation(db, conversation_id)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: uuid.UUID, db: AsyncSession = DB) -> None:
    await _conversation(db, conversation_id)
    await holds.require_workspace_free(db)
    # Feedback has no foreign key to messages: a typed comment goes here, the rating stays.
    await db.execute(
        text(
            "UPDATE message_feedback SET comment = NULL WHERE message_id IN"
            " (SELECT id FROM messages WHERE conversation_id = :c)"
        ),
        {"c": conversation_id},
    )
    await db.execute(text("DELETE FROM conversations WHERE id = :c"), {"c": conversation_id})


class FeedbackIn(BaseModel):
    rating: Literal[1, -1]
    reason: Literal["wrong", "incomplete", "wrong_source", "unclear", "other"] | None = None
    comment: str | None = Field(default=None, max_length=500)
    # Copy this question and answer to the curators. Only with a thumbs down; saving a rating
    # without it takes an earlier copy back.
    share: bool = False


@router.put("/messages/{message_id}/feedback", status_code=204, response_model=None)
async def rate_answer(
    message_id: uuid.UUID,
    body: FeedbackIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> Response | None:
    """Rate one of your own answers. Admins see the rating, reason and comment, never the chat.
    When sharing was asked for and nothing could be copied, the reply says so with a 200."""
    row = (
        await db.execute(
            text(
                "SELECT conversation_id, model, prompt_version FROM messages"
                " WHERE id = :m AND role = 'assistant'"
            ),
            {"m": message_id},
        )
    ).first()
    if row is None:
        raise not_found("answer")
    shown = {m.id: m for m in await load_messages(db, ctx, row[0])}
    if message_id not in shown or shown[message_id].withheld:
        raise not_found("answer")  # an answer you can no longer see cannot be rated
    comment = " ".join(body.comment.split()) if body.comment else None
    reason = body.reason if body.rating == -1 else None
    await db.execute(
        text(
            "INSERT INTO message_feedback (message_id, tenant_id, user_id, rating, reason,"
            " comment, model, prompt_version) VALUES (:m, app_tenant(), app_user(), :r, :why,"
            " :c, :model, :pv) ON CONFLICT (message_id) DO UPDATE SET rating = :r, reason = :why,"
            " comment = :c, updated_at = now()"
        ),
        {
            "m": message_id,
            "r": body.rating,
            "why": reason,
            "c": comment or None,
            "model": row[1],
            "pv": row[2],
        },
    )
    if body.share and body.rating == -1:
        if not await reports.share(db, message_id):
            return JSONResponse({"shared": False})
    else:
        await reports.remove(db, message_id)
    return None


@router.delete("/messages/{message_id}/feedback", status_code=204)
async def clear_feedback(message_id: uuid.UUID, db: AsyncSession = DB) -> None:
    await db.execute(
        text("DELETE FROM message_feedback WHERE message_id = :m AND user_id = app_user()"),
        {"m": message_id},
    )
    # Only the author sees the message, so only they can take the shared copy back.
    mine = await db.execute(text("SELECT 1 FROM messages WHERE id = :m"), {"m": message_id})
    if mine.first() is not None:
        await reports.remove(db, message_id)


class NeighbourOut(BaseModel):
    """A passage next to a cited one, which the model may have been given with it."""

    ordinal: int
    page: int | None
    text: str


class PassageOut(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    filename: str | None
    section: str | None
    page: int | None
    text: str
    extraction: str | None = None
    version_id: uuid.UUID
    ordinal: int
    mime_type: str
    # What `page` means for this file: page, slide, sheet, table, email, file or section.
    locator: str
    neighbours: list[NeighbourOut] = []


async def _neighbours(
    db: AsyncSession, version_id: uuid.UUID, ordinal: int, section: str | None, body: str
) -> list[NeighbourOut]:
    """The passages `surroundings.widen` may have added to this one. Answers do not record which
    did fit, so the viewer says "may"."""
    if not get_settings().answer_with_neighbours or is_table(body):
        return []
    rows = (
        await db.execute(
            text(
                "SELECT ordinal, page, text FROM chunks WHERE version_id = :v"
                " AND tenant_id = app_tenant() AND ordinal IN (:before, :after)"
                " AND section IS NOT DISTINCT FROM CAST(:s AS text) ORDER BY ordinal"
            ),
            {"v": version_id, "before": ordinal - 1, "after": ordinal + 1, "s": section},
        )
    ).all()
    return [NeighbourOut(ordinal=r[0], page=r[1], text=r[2]) for r in rows if not is_table(r[2])]


@router.get("/sources/{chunk_id}", response_model=PassageOut)
async def open_source(
    chunk_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> PassageOut:
    """A cited passage, with the permission checked again now. Denied and missing look alike."""
    if not can_read_content_by_role(ctx.role):
        raise not_found("source")
    row = (
        await db.execute(
            text(
                "SELECT c.id, c.document_id, d.title, v.filename, c.section, c.page, c.text,"
                " c.extraction, v.id, c.ordinal, v.mime_type"
                " FROM chunks c JOIN documents d ON d.id = c.document_id"
                " AND d.tenant_id = c.tenant_id"
                " JOIN document_versions v ON v.id = c.version_id"
                " WHERE c.id = :c AND c.tenant_id = app_tenant()"
                f" AND {acl_sql.SHOWN_NOW}"
            ),
            {"c": chunk_id},
        )
    ).first()
    if row is None:
        raise not_found("source")
    return PassageOut(
        chunk_id=row[0],
        document_id=row[1],
        document_title=row[2],
        filename=row[3],
        section=row[4],
        page=row[5],
        text=row[6],
        extraction=row[7],
        version_id=row[8],
        ordinal=row[9],
        mime_type=row[10],
        locator=locator_label(row[10]),
        neighbours=await _neighbours(db, row[8], row[9], row[4], row[6]),
    )
