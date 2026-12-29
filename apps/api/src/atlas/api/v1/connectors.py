"""What an admin sees of the sources synced into their workspace. Which sources there are is the
operator's configuration; here they can only be looked at, run and have removals confirmed."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz.policy import can_manage_workspace
from atlas.errors import ProblemError, forbidden, not_found

router = APIRouter(prefix="/admin/connectors", tags=["connectors"])


class ItemProblemOut(BaseModel):
    item: str
    problem: str


class SourceOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    status: str  # new, ok, paused, error or off
    message: str | None
    last_run_at: datetime | None
    documents: int
    pending_removals: int
    pending_digest: str | None  # sent back to confirm exactly those
    problems: list[ItemProblemOut]


class SourcesOut(BaseModel):
    workspace_id: uuid.UUID  # what the operator puts in the configuration
    sources: list[SourceOut]


def _require_admin(ctx: RequestContext) -> None:
    if not can_manage_workspace(ctx.role):
        raise forbidden("Only workspace admins can do this.")


@router.get("", response_model=SourcesOut)
async def sources(ctx: RequestContext = Depends(get_context), db: AsyncSession = DB) -> SourcesOut:
    _require_admin(ctx)
    rows = (
        await db.execute(
            text(
                "SELECT s.id, s.name, s.kind, s.status, s.message, s.last_run_at,"
                " s.pending_removals, s.pending_digest, (SELECT count(*) FROM connector_items i"
                " JOIN documents d ON d.id = i.document_id AND d.status = 'active'"
                " WHERE i.source_id = s.id)"
                " FROM connector_sources s WHERE s.tenant_id = app_tenant() ORDER BY s.name"
            )
        )
    ).all()
    problems: dict[uuid.UUID, list[ItemProblemOut]] = {}
    for source_id, item, problem in await db.execute(
        text(
            "SELECT source_id, external_id, problem FROM connector_items"
            " WHERE tenant_id = app_tenant() AND problem IS NOT NULL"
            # Files that were taken and then couldn't be processed.
            " UNION ALL SELECT i.source_id, i.external_id,"
            " COALESCE(n.error_message, 'Processing failed.') FROM connector_items i"
            " JOIN documents d ON d.id = i.document_id AND d.tenant_id = i.tenant_id"
            " AND d.status = 'active' JOIN LATERAL (SELECT v.status, j.error_message"
            " FROM document_versions v LEFT JOIN ingestion_jobs j ON j.version_id = v.id"
            " WHERE v.document_id = d.id AND v.tenant_id = d.tenant_id"
            " ORDER BY v.version_number DESC LIMIT 1) n ON n.status = 'failed'"
            " WHERE i.tenant_id = app_tenant() AND i.problem IS NULL"
            " ORDER BY 2 LIMIT 200"
        )
    ):
        problems.setdefault(source_id, []).append(ItemProblemOut(item=item, problem=problem))
    return SourcesOut(
        workspace_id=ctx.tenant_id,
        sources=[
            SourceOut(
                id=r[0],
                name=r[1],
                kind=r[2],
                status=r[3],
                message=r[4],
                last_run_at=r[5],
                pending_removals=r[6],
                pending_digest=r[7],
                documents=r[8],
                problems=problems.get(r[0], []),
            )
            for r in rows
        ],
    )


async def _request(
    db: AsyncSession, ctx: RequestContext, source_id: uuid.UUID, confirm: str | None = None
) -> None:
    _require_admin(ctx)
    name = (
        await db.execute(
            text(
                "SELECT name FROM connector_sources WHERE id = :i AND tenant_id = app_tenant()"
                " FOR UPDATE"
            ),
            {"i": source_id},
        )
    ).scalar_one_or_none()
    if name is None:
        raise not_found("source")
    if confirm is None:
        await db.execute(
            text(
                "UPDATE connector_sources SET run_requested = true"
                " WHERE id = :i AND tenant_id = app_tenant()"
            ),
            {"i": source_id},
        )
    else:
        done = await db.execute(
            text(
                "UPDATE connector_sources SET run_requested = true, confirmed_digest = :d"
                " WHERE id = :i AND tenant_id = app_tenant() AND pending_digest = :d RETURNING 1"
            ),
            {"i": source_id, "d": confirm},
        )
        if done.first() is None:
            raise ProblemError(
                409,
                "removals_changed",
                "Conflict",
                "What is gone from the source has changed. Look again, then confirm.",
            )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="connector.sync_request" if confirm is None else "connector.confirm_removals",
        resource_type="connector",
        resource_id=str(source_id),
        correlation_id=ctx.request_id,
    )


@router.post("/{source_id}/sync", status_code=202)
async def sync_now(
    source_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> None:
    await _request(db, ctx, source_id)


class ConfirmIn(BaseModel):
    digest: str = Field(min_length=1, max_length=64)


@router.post("/{source_id}/confirm-removals", status_code=202)
async def confirm_removals(
    source_id: uuid.UUID,
    body: ConfirmIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    """Let the next run delete the items that were shown as gone, and no others."""
    await _request(db, ctx, source_id, confirm=body.digest)
