"""Certifying an answer, and looking after certified answers.

Certifying needs a curator's role and the right to read every document behind the answer; the
role alone opens nothing. The text and the sources of a certified answer never change: editing
the wording makes a new one and retires the old, so a badge is never on text nobody checked.

Audit events carry the certified answer's id and nothing else.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_certify, can_read_content_by_role
from atlas.errors import ProblemError, forbidden, not_found
from atlas.rag import certified
from atlas.rag.citations import check
from atlas.rag.history import load_messages

router = APIRouter(tags=["certified answers"])

MAX_REVIEW_DAYS = 366
Wording = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class CertifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: uuid.UUID
    questions: list[Wording] = Field(min_length=1, max_length=10)
    content: Text
    review_by: date


class CertifiedPatch(BaseModel):
    """A field left out stays as it is. New content makes a new certified answer."""

    model_config = ConfigDict(extra="forbid")

    questions: list[Wording] | None = Field(default=None, min_length=1, max_length=10)
    content: Text | None = None
    review_by: date | None = None


class CertifiedSourceOut(BaseModel):
    n: int
    document_id: uuid.UUID
    title: str
    cited: bool


class CertifiedOut(BaseModel):
    id: uuid.UUID
    questions: list[str]
    content: str
    by: str | None
    at: datetime
    review_by: date
    # "changed", "replaced", "overdue" or "duplicate". Empty means it is being served.
    needs_review: list[str]
    sources: list[CertifiedSourceOut]


def _curator(ctx: RequestContext) -> None:
    if not (can_certify(ctx.role) and can_read_content_by_role(ctx.role)):
        raise forbidden("Your role can't certify answers.")


def _review_date(value: date) -> date:
    today = datetime.now(UTC).date()  # the database compares review dates in UTC
    if not today < value <= today + timedelta(days=MAX_REVIEW_DAYS):
        raise ProblemError(
            422,
            "bad_review_date",
            "Review date out of range",
            "Choose a date after today and no more than a year ahead.",
        )
    return value


def _citations(content: str, shown: int) -> tuple[str, set[int]]:
    checked = check(content, shown)
    if checked.abstained or checked.removed or not checked.cited:
        raise ProblemError(
            422,
            "bad_citations",
            "Check the citations",
            "A certified answer needs at least one citation, and only of its own sources.",
        )
    return checked.text, set(checked.cited)


def _stale() -> ProblemError:
    return ProblemError(
        409,
        "sources_changed",
        "The documents have changed",
        "A passage behind this answer has changed. Ask the question again and certify that.",
    )


async def _questions(db: AsyncSession, certified_id: uuid.UUID, wordings: list[str]) -> None:
    await db.execute(
        text("DELETE FROM certified_questions WHERE certified_id = :c"), {"c": certified_id}
    )
    seen: set[str] = set()
    for wording in wordings:
        plain = certified.normalise(wording)
        if not plain or plain in seen:
            continue
        seen.add(plain)
        await db.execute(
            text(
                "INSERT INTO certified_questions (tenant_id, certified_id, position, wording,"
                " normalised) VALUES (app_tenant(), :c, :p, :w, :n)"
            ),
            {"c": certified_id, "p": len(seen), "w": wording, "n": plain},
        )
    if not seen:
        raise ProblemError(422, "no_question", "No question", "Write the question it answers.")


async def _claim(
    db: AsyncSession, ctx: RequestContext, wordings: list[str], besides: uuid.UUID | None
) -> None:
    """Make sure the new wordings can be served: retire answers for the same words that no longer
    hold, and refuse if one still does. Only answers the caller can see are looked at."""
    # One claim at a time in a workspace, so two can't both find the words free.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('certify:' || app_tenant()::text))")
    )
    wanted = [w for w in (certified.normalise(q) for q in wordings) if w]
    for other, why in await certified.sharing_wording(db, wanted, besides):
        if not why:
            raise ProblemError(
                409,
                "duplicate_wording",
                "Already certified",
                "These words already have a certified answer. Change or withdraw it on the"
                " Certified page.",
            )
        await db.execute(
            text("UPDATE certified_answers SET retired_at = now() WHERE id = :c"), {"c": other}
        )
        await _audit(db, ctx, "certified.withdraw", other)


async def _insert(db: AsyncSession, content: str, review_by: date) -> uuid.UUID:
    return uuid.UUID(
        str(
            (
                await db.execute(
                    text(
                        "INSERT INTO certified_answers (tenant_id, content, created_by,"
                        " review_by) VALUES (app_tenant(), :t, app_user(), :r) RETURNING id"
                    ),
                    {"t": content, "r": review_by},
                )
            ).scalar_one()
        )
    )


async def _audit(db: AsyncSession, ctx: RequestContext, action: str, subject: uuid.UUID) -> None:
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action=action,
        resource_type="certified_answer",
        resource_id=str(subject),
        correlation_id=ctx.request_id,
    )


async def _read(db: AsyncSession, only: uuid.UUID | None = None) -> list[CertifiedOut]:
    """Live and needing review, for the documents the caller can read. Retired ones are gone."""
    one = "" if only is None else " AND ca.id = :i"
    rows = (
        await db.execute(
            text(
                "SELECT ca.id, ca.content, u.email, ca.created_at, ca.review_by,"
                f" {certified.REASONS} FROM certified_answers ca"
                " LEFT JOIN users u ON u.id = ca.created_by"
                " WHERE ca.tenant_id = app_tenant() AND ca.retired_at IS NULL"
                f" AND {certified.READABLE}{one} ORDER BY ca.created_at DESC, ca.id LIMIT 500"
            ),
            {} if only is None else {"i": only},
        )
    ).all()
    ids = [r[0] for r in rows]
    wordings: dict[uuid.UUID, list[str]] = {}
    sources: dict[uuid.UUID, list[CertifiedSourceOut]] = {}
    if ids:
        for c, w in (
            await db.execute(
                text(
                    "SELECT certified_id, wording FROM certified_questions"
                    " WHERE certified_id = ANY(:ids) ORDER BY certified_id, position"
                ),
                {"ids": ids},
            )
        ).all():
            wordings.setdefault(c, []).append(w)
        for c, n, d, title, cited in (
            await db.execute(
                text(
                    "SELECT cs.certified_id, cs.rank, cs.document_id, d.title, cs.cited"
                    " FROM certified_sources cs JOIN documents d ON d.id = cs.document_id"
                    " AND d.tenant_id = cs.tenant_id WHERE cs.certified_id = ANY(:ids)"
                    f" AND {acl_sql.CAN_READ}"
                    " ORDER BY cs.certified_id, cs.rank"
                ),
                {"ids": ids},
            )
        ).all():
            sources.setdefault(c, []).append(
                CertifiedSourceOut(n=n, document_id=d, title=title, cited=cited)
            )
    twice = await certified.duplicated(db, ids)
    return [
        CertifiedOut(
            id=r[0],
            content=r[1],
            by=r[2],
            at=r[3],
            review_by=r[4],
            needs_review=certified.reasons(r[5], r[6], r[7])
            + (["duplicate"] if r[0] in twice else []),
            questions=wordings.get(r[0], []),
            sources=sources.get(r[0], []),
        )
        for r in rows
    ]


async def _one(db: AsyncSession, certified_id: uuid.UUID) -> CertifiedOut:
    found = await _read(db, certified_id)
    if not found:
        raise not_found("certified answer")
    return found[0]


@router.post("/certified-answers", response_model=CertifiedOut, status_code=201)
async def certify(
    body: CertifyIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> CertifiedOut:
    """Certifies the first answer of one of the caller's own conversations."""
    _curator(ctx)
    review_by = _review_date(body.review_by)
    row = (
        await db.execute(
            text(
                "SELECT m.conversation_id, m.certified_id, m.status, NOT EXISTS ("
                " SELECT 1 FROM messages e WHERE e.conversation_id = m.conversation_id"
                " AND e.role = 'assistant' AND e.seq < m.seq)"
                " FROM messages m WHERE m.id = :m AND m.role = 'assistant'"
            ),
            {"m": body.message_id},
        )
    ).first()
    if row is None:
        raise not_found("answer")
    conversation_id, already, status, first = row
    if already is not None:
        raise ProblemError(
            409, "already_certified", "Already certified", "This answer is a certified one."
        )
    if not first or status != "complete":
        raise ProblemError(
            422,
            "not_certifiable",
            "Can't certify this answer",
            "Only a first answer with citations can be certified.",
        )
    message = next(
        m for m in await load_messages(db, ctx, conversation_id) if m.id == body.message_id
    )
    if message.withheld:
        raise not_found("answer")
    # Every passage behind the text, used or not. A title-only source has no passage, so the
    # document's version now is what is recorded for it.
    sources = (
        await db.execute(
            text(
                "SELECT s.rank, s.document_id, s.chunk_id, s.inherited, s.score, s.similarity,"
                " d.current_version_id, s.chunk_id IS NULL OR EXISTS (SELECT 1 FROM chunks c"
                " WHERE c.id = s.chunk_id AND c.document_id = d.id AND c.tenant_id = d.tenant_id"
                " AND c.version_id = d.current_version_id)"
                " FROM answer_sources s JOIN documents d ON d.id = s.document_id"
                " AND d.tenant_id = s.tenant_id WHERE s.message_id = :m ORDER BY s.rank"
                " FOR SHARE OF d"
            ),
            {"m": body.message_id},
        )
    ).all()
    if not all(s[7] for s in sources):
        raise _stale()
    content, cited = _citations(body.content, sum(1 for s in sources if not s[3]))
    await _claim(db, ctx, body.questions, None)
    new_id = await _insert(db, content, review_by)
    await _questions(db, new_id, body.questions)
    for rank, document, chunk, inherited, score, similarity, version, _ok in sources:
        await db.execute(
            text(
                "INSERT INTO certified_sources (tenant_id, certified_id, rank, document_id,"
                " version_id, chunk_id, cited, inherited, score, similarity) VALUES"
                " (app_tenant(), :c, :r, :d, :v, :ch, :ci, :in, :sc, :si)"
            ),
            {
                "c": new_id,
                "r": rank,
                "d": document,
                "v": version,
                "ch": chunk,
                "ci": rank in cited and not inherited,
                "in": inherited,
                "sc": score,
                "si": similarity,
            },
        )
    await _audit(db, ctx, "certified.create", new_id)
    return await _one(db, new_id)


@router.get("/certified-answers", response_model=list[CertifiedOut])
async def list_certified(
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[CertifiedOut]:
    _curator(ctx)
    return await _read(db)


@router.get("/certified-answers/{certified_id}", response_model=CertifiedOut)
async def get_certified(
    certified_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> CertifiedOut:
    _curator(ctx)
    return await _one(db, certified_id)


@router.patch("/certified-answers/{certified_id}", response_model=CertifiedOut)
async def change_certified(
    certified_id: uuid.UUID,
    body: CertifiedPatch,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> CertifiedOut:
    _curator(ctx)
    # One change at a time: the second of two waits here, then sees what the first did.
    await db.execute(
        text("SELECT 1 FROM certified_answers WHERE id = :c FOR UPDATE"), {"c": certified_id}
    )
    current = await _one(db, certified_id)
    review_by = current.review_by if body.review_by is None else _review_date(body.review_by)
    subject = certified_id
    # Different text or a different main question is a different thing to have checked, so it
    # becomes a new certified answer under the name of whoever checked it.
    rewritten = body.content is not None and body.content != current.content
    asks_other = body.questions is not None and certified.normalise(
        body.questions[0]
    ) != certified.normalise(current.questions[0])
    if rewritten or asks_other:
        if "changed" in current.needs_review:
            raise _stale()
        shown = (
            await db.execute(
                text(
                    "SELECT count(*) FROM certified_sources WHERE certified_id = :c"
                    " AND NOT inherited"
                ),
                {"c": certified_id},
            )
        ).scalar_one()
        content, cited = _citations(body.content or current.content, shown)
        # Held until this is saved, so a document can't be deleted underneath the copy.
        held = (
            await db.execute(
                text(
                    "SELECT d.id FROM documents d WHERE d.status = 'active' AND d.id IN"
                    " (SELECT document_id FROM certified_sources WHERE certified_id = :c)"
                    " FOR SHARE OF d"
                ),
                {"c": certified_id},
            )
        ).all()
        wanted = (
            await db.execute(
                text(
                    "SELECT count(DISTINCT document_id) FROM certified_sources"
                    " WHERE certified_id = :c"
                ),
                {"c": certified_id},
            )
        ).scalar_one()
        if len(held) != wanted:
            raise not_found("certified answer")
        await _claim(db, ctx, body.questions or current.questions, certified_id)
        retired = await db.execute(
            text(
                "UPDATE certified_answers SET retired_at = now() WHERE id = :c"
                " AND retired_at IS NULL RETURNING id"
            ),
            {"c": certified_id},
        )
        if retired.first() is None:  # someone else changed it meanwhile
            raise not_found("certified answer")
        subject = await _insert(db, content, _review_date(review_by))
        await db.execute(
            text(
                "INSERT INTO certified_sources (tenant_id, certified_id, rank, document_id,"
                " version_id, chunk_id, cited, inherited, score, similarity)"
                " SELECT tenant_id, :new, rank, document_id, version_id, chunk_id,"
                " NOT inherited AND rank = ANY(:cited), inherited, score, similarity"
                " FROM certified_sources WHERE certified_id = :old"
            ),
            {"new": subject, "old": certified_id, "cited": sorted(cited)},
        )
        await _questions(db, subject, body.questions or current.questions)
    else:
        if body.questions is not None:
            await _claim(db, ctx, body.questions, certified_id)
            await _questions(db, certified_id, body.questions)
        if body.review_by is not None:
            await db.execute(
                text("UPDATE certified_answers SET review_by = :r WHERE id = :c"),
                {"r": review_by, "c": certified_id},
            )
    await _audit(db, ctx, "certified.update", subject)
    return await _one(db, subject)


@router.delete("/certified-answers/{certified_id}", status_code=204)
async def withdraw(
    certified_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    _curator(ctx)
    await _one(db, certified_id)
    await db.execute(
        text("UPDATE certified_answers SET retired_at = now() WHERE id = :c"),
        {"c": certified_id},
    )
    await _audit(db, ctx, "certified.withdraw", certified_id)
