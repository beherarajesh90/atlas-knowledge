"""Hybrid search: BM25 and vector retrieval, fused by reciprocal rank, rechecked in Postgres."""

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.v1.ingest import get_runtime
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_read_content_by_role
from atlas.errors import forbidden
from atlas.ingestion.parsers import locator_label
from atlas.ingestion.runtime import Runtime
from atlas.observability.spans import span
from atlas.rag import scope as scoping

router = APIRouter(tags=["search"])

CANDIDATES = 50
RRF_K = 60


class SearchIn(BaseModel):
    # A misplaced scope field must not be dropped and read as "everything".
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(10, ge=1, le=25)
    scope: scoping.ScopeIn | None = None

    _not_null = field_validator("scope", mode="before")(scoping.refuse_null)


class Hit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    section: str | None
    page: int | None
    text: str
    score: float
    # Cosine similarity of the passage to the question (0 to 1), or None when only keyword search
    # found it. Answer generation uses this to decide when nothing relevant was found.
    similarity: float | None = None
    # "ocr" when the passage was recognised from an image and may contain mistakes.
    extraction: str | None = None
    # What `page` means for this file: page, slide, sheet, table, email, file or section.
    locator: str = "section"
    # The document's review date has passed.
    review_overdue: bool = False


class SearchOut(BaseModel):
    hits: list[Hit]


def fuse(rankings: list[list[uuid.UUID]]) -> list[tuple[uuid.UUID, float]]:
    """Reciprocal rank fusion: a chunk scores higher the nearer the top of each list it is."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for rank, cid in enumerate(ranking):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
    return sorted(scores.items(), key=lambda kv: (-kv[1], str(kv[0])))


async def caller_principals(db: AsyncSession, ctx: RequestContext) -> list[str]:
    groups = (
        (
            await db.execute(
                text(
                    "SELECT group_id FROM group_memberships WHERE user_id = app_user()"
                    " AND tenant_id = app_tenant()"
                )
            )
        )
        .scalars()
        .all()
    )
    return [f"user:{ctx.user_id}", f"workspace:{ctx.tenant_id}", *(f"group:{g}" for g in groups)]


async def search_chunks(
    db: AsyncSession,
    rt: Runtime,
    ctx: RequestContext,
    query: str,
    limit: int,
    scope: scoping.Scope | None = None,
) -> list[Hit]:
    only: list[uuid.UUID] | None = None
    if scope is not None:
        only = await scoping.documents(db, scope)
        if not only:
            return []
    principals = await caller_principals(db, ctx)
    without = await scoping.replaced(db, scope)
    await rt.index.ensure()
    with span("embed.query", model=rt.embedder.model_id):
        vector = await rt.embedder.embed_query(query)
    with span("search.index"):
        lexical = await rt.index.bm25(ctx.tenant_id, principals, query, CANDIDATES, only, without)
        semantic = await rt.index.knn(ctx.tenant_id, principals, vector, CANDIDATES, only, without)
    similarity = dict(semantic)
    fused = fuse([[i for i, _ in lexical], [i for i, _ in semantic]])
    if not fused:
        return []
    ids = [cid for cid, _ in fused]
    # The index only narrows the candidates. Postgres decides: the caller must still be allowed
    # to read the document, the document must be active, and the chunk must belong to its
    # current version, be inside the scope and not be replaced. A stale index entry therefore
    # cannot leak anything.
    inside = "" if only is None else " AND c.document_id = ANY(:docs)"
    if without:
        inside += " AND NOT c.document_id = ANY(:without)"
    rows = (
        await db.execute(
            text(
                "SELECT c.id, c.document_id, d.title, c.section, c.page, c.text, c.extraction,"
                f" v.mime_type, {acl_sql.OVERDUE} FROM chunks c"
                " JOIN documents d ON d.id = c.document_id"
                " AND d.tenant_id = c.tenant_id"
                " JOIN document_versions v ON v.id = c.version_id"
                " WHERE c.id = ANY(:ids) AND c.tenant_id = app_tenant() AND d.status = 'active'"
                f" AND d.current_version_id = c.version_id AND {acl_sql.CAN_READ}{inside}"
            ),
            {"ids": ids, "docs": only, "without": without},
        )
    ).all()
    by_id = {r[0]: r for r in rows}
    hits: list[Hit] = []
    for cid, score in fused:
        r = by_id.get(cid)
        if r is not None:
            hits.append(
                Hit(
                    chunk_id=r[0],
                    document_id=r[1],
                    document_title=r[2],
                    section=r[3],
                    page=r[4],
                    text=r[5],
                    score=round(score, 5),
                    similarity=round(similarity[cid], 4) if cid in similarity else None,
                    extraction=r[6],
                    locator=locator_label(r[7]),
                    review_overdue=r[8],
                )
            )
        if len(hits) == limit:
            break
    return hits


@router.post("/search", response_model=SearchOut)
async def search(
    body: SearchIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    rt: Runtime = Depends(get_runtime),
) -> SearchOut:
    if not can_read_content_by_role(ctx.role):
        raise forbidden("Your role can't search document content.")
    scope = None
    if body.scope is not None:
        scope = body.scope.to_scope()
        await scoping.check(db, ctx, scope)
    hits = await search_chunks(db, rt, ctx, body.query.strip(), body.limit, scope)
    return SearchOut(hits=hits)
