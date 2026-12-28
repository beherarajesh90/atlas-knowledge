"""What curators learn from answers that failed: unanswered questions, shared reports, and the
test cases made from them.

Nothing here reads anyone's conversation. A gap is a bare question and a report is a copy its
author chose to share. Document rules still apply: a report's answer and a test case are shown
only to a curator who can read every document behind them.
"""

import asyncio
import json
import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_read_content_by_role, can_view_quality
from atlas.errors import ProblemError, forbidden, not_found
from atlas.rag import gaps
from atlas.rag.certified import normalise

router = APIRouter(tags=["feedback loop"])

LISTED = 200
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def _curator(ctx: RequestContext) -> None:
    if not (can_view_quality(ctx.role) and can_read_content_by_role(ctx.role)):
        raise forbidden("Your role can't see this.")


# The curator may read every document listed for `r` or `c`, and none of them is gone.
def _all_readable(table: str, column: str, parent: str) -> str:
    return (
        f"NOT EXISTS (SELECT 1 FROM {table} x LEFT JOIN documents d ON d.id = x.document_id"
        " AND d.tenant_id = x.tenant_id AND d.status = 'active'"
        f" WHERE x.{column} = {parent}.id AND (d.id IS NULL OR NOT {acl_sql.CAN_READ}))"
    )


# ---- unanswered questions ----------------------------------------------------------------------


class GapOut(BaseModel):
    id: uuid.UUID
    question: str
    day: date


class GapGroupOut(BaseModel):
    question: str  # the newest wording of the group
    items: list[GapOut]


@router.get("/content-gaps", response_model=list[GapGroupOut])
async def list_gaps(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[GapGroupOut]:
    _curator(ctx)
    # Grouped with the newest model's embeddings only: two models' vectors can't be compared.
    rows = (
        await db.execute(
            text(
                "SELECT id, question, day, embedding FROM content_gaps"
                " WHERE tenant_id = app_tenant() AND model = (SELECT model FROM content_gaps"
                " WHERE tenant_id = app_tenant() ORDER BY day DESC, id LIMIT 1)"
                " ORDER BY day DESC, id LIMIT :n"
            ),
            {"n": gaps.GROUPED},
        )
    ).all()
    found = [gaps.Gap(str(r[0]), r[1], r[2], list(r[3])) for r in rows]
    return [
        GapGroupOut(
            question=members[0].question,
            items=[GapOut(id=uuid.UUID(g.id), question=g.question, day=g.day) for g in members],
        )
        # Off the event loop: comparing hundreds of vectors would hold every other request.
        for members in sorted(await asyncio.to_thread(gaps.group, found), key=len, reverse=True)
    ]


@router.delete("/content-gaps/{gap_id}", status_code=204)
async def delete_gap(
    gap_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> None:
    _curator(ctx)
    gone = await db.execute(
        text("DELETE FROM content_gaps WHERE id = :i AND tenant_id = app_tenant() RETURNING id"),
        {"i": gap_id},
    )
    if gone.first() is None:
        raise not_found("question")


# ---- shared reports ----------------------------------------------------------------------------


class ReportSourceOut(BaseModel):
    n: int
    document_id: uuid.UUID
    title: str
    cited: bool
    passage: str | None


class ReportOut(BaseModel):
    id: uuid.UUID
    day: date
    question: str
    status: str
    # None when the answer rests on documents this curator can't read.
    answer: str | None
    sources: list[ReportSourceOut]


@router.get("/feedback-reports", response_model=list[ReportOut])
async def list_reports(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[ReportOut]:
    _curator(ctx)
    rows = (
        await db.execute(
            text(
                "SELECT r.id, r.day, r.question, r.status, r.answer,"
                f" {_all_readable('report_sources', 'report_id', 'r')},"
                " EXISTS (SELECT 1 FROM report_sources s WHERE s.report_id = r.id)"
                " FROM feedback_reports r WHERE r.tenant_id = app_tenant()"
                " ORDER BY r.day DESC, r.id LIMIT :n"
            ),
            {"n": LISTED},
        )
    ).all()
    # An answer with nothing recorded behind it can't be checked, so only an abstention, which
    # is a fixed sentence, is shown without sources.
    open_ids = [r[0] for r in rows if r[5] and (r[6] or r[3] == "abstained")]
    sources: dict[uuid.UUID, list[ReportSourceOut]] = {}
    if open_ids:
        for s in (
            await db.execute(
                text(
                    "SELECT s.report_id, s.rank, s.document_id, d.title, s.cited,"
                    # Text the document no longer holds is not shown again.
                    " CASE WHEN EXISTS (SELECT 1 FROM chunks c WHERE c.id = s.chunk_id"
                    " AND c.tenant_id = s.tenant_id AND c.version_id = d.current_version_id)"
                    " THEN s.passage END"
                    " FROM report_sources s JOIN documents d ON d.id = s.document_id"
                    " AND d.tenant_id = s.tenant_id WHERE s.report_id = ANY(:ids)"
                    " ORDER BY s.report_id, s.rank"
                ),
                {"ids": open_ids},
            )
        ).all():
            sources.setdefault(s[0], []).append(
                ReportSourceOut(n=s[1], document_id=s[2], title=s[3], cited=s[4], passage=s[5])
            )
    return [
        ReportOut(
            id=r[0],
            day=r[1],
            question=r[2],
            status=r[3],
            answer=r[4] if r[0] in open_ids else None,
            sources=sources.get(r[0], []),
        )
        for r in rows
    ]


# ---- test cases --------------------------------------------------------------------------------


class CaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question
    expected: Phrase | None = None  # a phrase the answer must contain
    should_abstain: bool = False
    document_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    report_id: uuid.UUID | None = None
    gap_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> "CaseIn":
        if self.should_abstain:
            if self.expected is not None or self.document_ids:
                raise ValueError("a question that shouldn't be answered has no phrase or documents")
        elif self.expected is None:
            raise ValueError("say what the answer must contain, or that it shouldn't be answered")
        if self.report_id is not None and self.gap_id is not None:
            raise ValueError("a case comes from a report or a gap, not both")
        return self


class CaseDocumentOut(BaseModel):
    id: uuid.UUID
    title: str


class CaseOut(BaseModel):
    id: uuid.UUID
    question: str
    expected: str | None
    should_abstain: bool
    documents: list[CaseDocumentOut]
    # True when the case goes if the report or question it came from goes.
    linked: bool
    created_at: datetime


async def _cases(db: AsyncSession, only: uuid.UUID | None = None) -> list[CaseOut]:
    rows = (
        await db.execute(
            text(
                "SELECT c.id, c.question, c.expected, c.should_abstain,"
                " c.report_id IS NOT NULL OR c.gap_id IS NOT NULL, c.created_at"
                " FROM eval_cases c WHERE c.tenant_id = app_tenant()"
                f" AND {_all_readable('eval_case_documents', 'case_id', 'c')}"
                " AND (CAST(:only AS uuid) IS NULL OR c.id = :only)"
                " ORDER BY c.created_at DESC, c.id"
            ),
            {"only": only},
        )
    ).all()
    documents: dict[uuid.UUID, list[CaseDocumentOut]] = {}
    if rows:
        for d in (
            await db.execute(
                text(
                    "SELECT x.case_id, x.document_id, d.title FROM eval_case_documents x"
                    " JOIN documents d ON d.id = x.document_id AND d.tenant_id = x.tenant_id"
                    " WHERE x.case_id = ANY(:ids) AND x.cite ORDER BY d.title, d.id"
                ),
                {"ids": [r[0] for r in rows]},
            )
        ).all():
            documents.setdefault(d[0], []).append(CaseDocumentOut(id=d[1], title=d[2]))
    return [
        CaseOut(
            id=r[0],
            question=r[1],
            expected=r[2],
            should_abstain=r[3],
            documents=documents.get(r[0], []),
            linked=r[4],
            created_at=r[5],
        )
        for r in rows
    ]


@router.get("/test-cases", response_model=list[CaseOut])
async def list_cases(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[CaseOut]:
    _curator(ctx)
    return await _cases(db)


async def _behind(db: AsyncSession, report_id: uuid.UUID) -> list[uuid.UUID]:
    """The documents a report rests on, cited or not, when this curator can read them all. Then
    they saw the answer and its passages, and what they type may come from any of them."""
    named = (
        await db.execute(
            text(
                "SELECT count(DISTINCT document_id) FROM report_sources WHERE report_id = :r"
                " AND tenant_id = app_tenant()"
            ),
            {"r": report_id},
        )
    ).scalar_one()
    held = (
        await db.execute(
            text(
                "SELECT d.id FROM documents d WHERE d.status = 'active' AND d.id IN"
                " (SELECT document_id FROM report_sources WHERE report_id = :r"
                f" AND tenant_id = app_tenant()) AND {acl_sql.CAN_READ} FOR SHARE OF d"
            ),
            {"r": report_id},
        )
    ).all()
    return [r[0] for r in held] if len(held) == named else []


@router.post("/test-cases", response_model=CaseOut, status_code=201)
async def create_case(
    body: CaseIn, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> CaseOut:
    _curator(ctx)
    wanted = list(dict.fromkeys(body.document_ids))
    if wanted:
        readable = (
            await db.execute(
                text(
                    "SELECT d.id FROM documents d WHERE d.id = ANY(:ids)"
                    f" AND d.status = 'active' AND {acl_sql.CAN_READ} FOR SHARE OF d"
                ),
                {"ids": wanted},
            )
        ).all()
        if len(readable) != len(wanted):
            raise not_found("document")
    # A case stays tied to what it came from only while it asks the same thing.
    links: dict[str, uuid.UUID | None] = {"report_id": None, "gap_id": None}
    for name, table, value in (
        ("report_id", "feedback_reports", body.report_id),
        ("gap_id", "content_gaps", body.gap_id),
    ):
        if value is None:
            continue
        asked = (
            await db.execute(
                text(
                    f"SELECT question FROM {table} WHERE id = :i AND tenant_id = app_tenant()"
                    " FOR KEY SHARE"  # so it can't be removed before the case points at it
                ),
                {"i": value},
            )
        ).scalar_one_or_none()
        if asked is None:
            raise not_found("report" if name == "report_id" else "question")
        if normalise(asked) == normalise(body.question):
            links[name] = value
    behind = [] if body.report_id is None else await _behind(db, body.report_id)
    if body.expected is not None and not wanted and not behind:
        raise ProblemError(
            422,
            "documents_required",
            "Choose a document",
            "Choose the document the phrase comes from. The case is shown only to people who can"
            " read it.",
        )
    case_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO eval_cases (id, tenant_id, question, expected, should_abstain,"
            " report_id, gap_id, created_by) VALUES (:i, app_tenant(), :q, :e, :a, :r, :g,"
            " app_user())"
        ),
        {
            "i": case_id,
            "q": body.question,
            "e": body.expected,
            "a": body.should_abstain,
            "r": links["report_id"],
            "g": links["gap_id"],
        },
    )
    for document in dict.fromkeys([*wanted, *behind]):
        await db.execute(
            text(
                "INSERT INTO eval_case_documents (tenant_id, case_id, document_id, cite)"
                " VALUES (app_tenant(), :c, :d, :q)"
            ),
            {"c": case_id, "d": document, "q": document in wanted},
        )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="test_case.create",
        resource_type="test_case",
        resource_id=str(case_id),
        correlation_id=ctx.request_id,
    )
    return (await _cases(db, case_id))[0]


@router.get("/test-cases/export")
async def export_cases(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> Response:
    """The cases this curator can see, one per line, in the format of `evals/datasets` with
    document ids in place of file names."""
    _curator(ctx)
    lines: list[str] = []
    for case in await _cases(db):
        ids = [str(d.id) for d in case.documents]
        record: dict[str, Any] = {
            "id": str(case.id),
            "kind": "workspace",
            "split": "report",
            "caller_groups": [],
            "turns": [case.question],
            "relevant_documents": ids,
            "must_cite": ids,
            "must_include": [case.expected] if case.expected else [],
            "must_not_include": [],
            "forbidden_documents": [],
            "should_abstain": case.should_abstain,
        }
        lines.append(json.dumps(record, ensure_ascii=False))
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="test_case.export",
        resource_type="test_case",
        correlation_id=ctx.request_id,
        detail={"cases": len(lines)},
    )
    return Response(
        "".join(f"{line}\n" for line in lines),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="cases.jsonl"'},
    )


@router.delete("/test-cases/{case_id}", status_code=204)
async def delete_case(
    case_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> None:
    _curator(ctx)
    if not await _cases(db, case_id):
        raise not_found("test case")
    await db.execute(
        text("DELETE FROM eval_cases WHERE id = :i AND tenant_id = app_tenant()"), {"i": case_id}
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="test_case.delete",
        resource_type="test_case",
        resource_id=str(case_id),
        correlation_id=ctx.request_id,
    )
