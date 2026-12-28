"""Collections and the documents in them.

Audit events carry ids and no names: auditors read the audit log and are not meant to see
collections.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.v1.ingest import manageable
from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz import documents as acl_sql
from atlas.authz.collections import visible
from atlas.authz.policy import can_curate_collections, can_read_content_by_role
from atlas.errors import ProblemError, forbidden, not_found

router = APIRouter(tags=["collections"])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class CollectionIn(BaseModel):
    name: Name


class CollectionOut(BaseModel):
    id: uuid.UUID
    name: str
    documents: int  # how many the caller may read


class MembershipIn(BaseModel):
    collection_ids: list[uuid.UUID] = Field(max_length=50)


def _require_curator(ctx: RequestContext) -> None:
    if not can_curate_collections(ctx.role):
        raise forbidden("Only admins and knowledge managers can manage collections.")


def _taken() -> ProblemError:
    return ProblemError(409, "collection_exists", "Conflict", "A collection with that name exists.")


async def _one(db: AsyncSession, ctx: RequestContext, collection_id: uuid.UUID) -> CollectionOut:
    found = await visible(db, ctx.role, [collection_id])
    if not found:
        raise not_found("collection")
    return CollectionOut(id=found[0][0], name=found[0][1], documents=found[0][2])


async def _audit(
    db: AsyncSession,
    ctx: RequestContext,
    action: str,
    resource_type: str,
    resource_id: uuid.UUID,
    detail: dict[str, str] | None = None,
) -> None:
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        correlation_id=ctx.request_id,
        detail=detail,
    )


@router.get("/collections", response_model=list[CollectionOut])
async def list_collections(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[CollectionOut]:
    return [CollectionOut(id=i, name=n, documents=c) for i, n, c in await visible(db, ctx.role)]


@router.post("/collections", response_model=CollectionOut, status_code=201)
async def create_collection(
    body: CollectionIn, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> CollectionOut:
    _require_curator(ctx)
    try:
        async with db.begin_nested():
            new_id = (
                await db.execute(
                    text(
                        "INSERT INTO collections (tenant_id, name, created_by)"
                        " VALUES (app_tenant(), :n, app_user()) RETURNING id"
                    ),
                    {"n": body.name},
                )
            ).scalar_one()
    except IntegrityError:
        raise _taken() from None
    await _audit(db, ctx, "collection.create", "collection", new_id)
    return CollectionOut(id=new_id, name=body.name, documents=0)


@router.patch("/collections/{collection_id}", response_model=CollectionOut)
async def rename_collection(
    collection_id: uuid.UUID,
    body: CollectionIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> CollectionOut:
    _require_curator(ctx)
    await _one(db, ctx, collection_id)
    try:
        async with db.begin_nested():
            await db.execute(
                text("UPDATE collections SET name = :n WHERE id = :i AND tenant_id = app_tenant()"),
                {"n": body.name, "i": collection_id},
            )
    except IntegrityError:
        raise _taken() from None
    await _audit(db, ctx, "collection.rename", "collection", collection_id)
    return await _one(db, ctx, collection_id)


@router.delete("/collections/{collection_id}", status_code=204)
async def delete_collection(
    collection_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    """Removes the label. The documents stay."""
    _require_curator(ctx)
    await _one(db, ctx, collection_id)
    await db.execute(
        text("DELETE FROM collections WHERE id = :i AND tenant_id = app_tenant()"),
        {"i": collection_id},
    )
    await _audit(db, ctx, "collection.delete", "collection", collection_id)


async def _of_document(
    db: AsyncSession, ctx: RequestContext, document_id: uuid.UUID
) -> list[CollectionOut]:
    ids = list(
        (
            await db.execute(
                text(
                    "SELECT collection_id FROM collection_documents"
                    " WHERE document_id = :d AND tenant_id = app_tenant()"
                ),
                {"d": document_id},
            )
        ).scalars()
    )
    return [
        CollectionOut(id=i, name=n, documents=c) for i, n, c in await visible(db, ctx.role, ids)
    ]


@router.get("/documents/{document_id}/collections", response_model=list[CollectionOut])
async def document_collections(
    document_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[CollectionOut]:
    """Whoever can read a document sees the names of its collections."""
    readable = (
        can_read_content_by_role(ctx.role)
        and (
            await db.execute(
                text(
                    "SELECT 1 FROM documents d WHERE d.id = :d AND d.tenant_id = app_tenant()"
                    f" AND d.status = 'active' AND {acl_sql.CAN_READ}"
                ),
                {"d": document_id},
            )
        ).first()
    )
    if not readable:
        raise not_found("document", audit=True)
    return await _of_document(db, ctx, document_id)


@router.put("/documents/{document_id}/collections", response_model=list[CollectionOut])
async def set_document_collections(
    document_id: uuid.UUID,
    body: MembershipIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[CollectionOut]:
    """Replace the document's collections. Tagging shows a name to everyone who can read the
    document, so it takes a curator who also manages it."""
    await manageable(db, ctx, document_id)
    _require_curator(ctx)
    wanted = set(body.collection_ids)
    if len(await visible(db, ctx.role, list(wanted))) != len(wanted):
        raise not_found("collection")
    current = {c.id for c in await _of_document(db, ctx, document_id)}
    for added in wanted - current:
        try:
            async with db.begin_nested():
                await db.execute(
                    text(
                        "INSERT INTO collection_documents (tenant_id, collection_id, document_id,"
                        " added_by) VALUES (app_tenant(), :c, :d, app_user())"
                        " ON CONFLICT DO NOTHING"
                    ),
                    {"c": added, "d": document_id},
                )
        except IntegrityError:  # deleted since the check above
            raise not_found("collection") from None
        await _audit(
            db,
            ctx,
            "collection.document_add",
            "document",
            document_id,
            {"collection_id": str(added)},
        )
    for removed in current - wanted:
        await db.execute(
            text(
                "DELETE FROM collection_documents WHERE collection_id = :c AND document_id = :d"
                " AND tenant_id = app_tenant()"
            ),
            {"c": removed, "d": document_id},
        )
        await _audit(
            db,
            ctx,
            "collection.document_remove",
            "document",
            document_id,
            {"collection_id": str(removed)},
        )
    return await _of_document(db, ctx, document_id)
