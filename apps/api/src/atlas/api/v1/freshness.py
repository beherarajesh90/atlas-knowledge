"""When a document should be looked at again, and which document replaced it.

Both are content decisions, so they take ownership or a manage grant. A replacement changes what
other people get from search, but only those who can read the newer document.
"""

import uuid
from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.v1.documents import DocumentOut, _load
from atlas.api.v1.ingest import manageable
from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz import documents as acl_sql
from atlas.errors import ProblemError, not_found

router = APIRouter(tags=["documents"])


class FreshnessIn(BaseModel):
    """A field left out stays as it is. Null clears it."""

    model_config = ConfigDict(extra="forbid")

    review_by: date | None = None
    replaced_by: uuid.UUID | None = None


@router.patch("/documents/{document_id}/freshness", response_model=DocumentOut)
async def set_freshness(
    document_id: uuid.UUID,
    body: FreshnessIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> DocumentOut:
    await manageable(db, ctx, document_id)
    changes = body.model_fields_set
    detail: dict[str, str | None] = {}
    if "replaced_by" in changes and body.replaced_by is not None:
        await _check_replacement(db, document_id, body.replaced_by)
    for field in ("review_by", "replaced_by"):
        if field not in changes:
            continue
        value = getattr(body, field)
        await db.execute(
            text(f"UPDATE documents SET {field} = :v WHERE id = :i AND tenant_id = app_tenant()"),
            {"v": value, "i": document_id},
        )
        detail[field] = None if value is None else str(value)
    if detail:
        await audit_in(
            db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.user_id,
            action="document.freshness",
            resource_type="document",
            resource_id=str(document_id),
            correlation_id=ctx.request_id,
            detail=detail,
        )
    return await _load(db, ctx, document_id)


async def _check_replacement(db: AsyncSession, old: uuid.UUID, new: uuid.UUID) -> None:
    later = (
        await db.execute(
            text(
                "SELECT d.created_at > (SELECT created_at FROM documents WHERE id = :old)"
                " FROM documents d WHERE d.id = :new AND d.tenant_id = app_tenant()"
                f" AND d.status = 'active' AND {acl_sql.CAN_READ}"
            ),
            {"old": old, "new": new},
        )
    ).scalar_one_or_none()
    if later is None:
        raise not_found("document", audit=True)
    if not later:
        raise ProblemError(
            422,
            "not_newer",
            "Not a newer document",
            "The replacement has to have been added after the document it replaces.",
        )
