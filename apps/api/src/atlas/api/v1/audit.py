import csv
import io
import json
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.pagination import decode_cursor, encode_cursor
from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz.policy import can_view_audit_log
from atlas.errors import forbidden

router = APIRouter(prefix="/admin", tags=["audit"])


class AuditEventOut(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_email: str | None
    action: str
    resource_type: str
    resource_id: str | None
    outcome: str
    correlation_id: str | None
    detail: dict[str, Any]
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEventOut]
    next_cursor: str | None


@router.get("/audit-events", response_model=AuditPage)
async def audit_events(
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    action: str | None = None,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> AuditPage:
    if not can_view_audit_log(ctx.role):
        raise forbidden()
    params: dict[str, object] = {"n": limit + 1}
    cond = "e.tenant_id = app_tenant()"
    if action:
        cond += " AND e.action = :a"
        params["a"] = action
    after = decode_cursor(cursor)
    if after:
        cond += " AND (e.created_at, e.id) < (:ts, :cid)"
        params.update(ts=after[0], cid=after[1])
    rows = (
        await db.execute(
            text(
                "SELECT e.id, e.actor_id, e.action, e.resource_type, e.resource_id, e.outcome,"
                " e.correlation_id, e.detail, e.created_at, u.email FROM audit_events e"
                " LEFT JOIN users u ON u.id = e.actor_id"
                f" WHERE {cond} ORDER BY e.created_at DESC, e.id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    items = [
        AuditEventOut(
            id=r[0],
            actor_id=r[1],
            action=r[2],
            resource_type=r[3],
            resource_id=r[4],
            outcome=r[5],
            correlation_id=r[6],
            detail=r[7],
            created_at=r[8],
            actor_email=r[9],
        )
        for r in rows[:limit]
    ]
    nxt = encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit else None
    return AuditPage(items=items, next_cursor=nxt)


CSV_ROWS = 50_000


def _cell(value: object) -> str:
    """A spreadsheet runs a cell that starts like a formula, so such text gets a quote first."""
    s = "" if value is None else str(value)
    return f"'{s}" if s.lstrip()[:1] in ("=", "+", "-", "@") or s[:1] in ("\t", "\r") else s


@router.get("/audit-events.csv")
async def audit_csv(
    action: str | None = Query(None, max_length=100),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> Response:
    """The newest events as a file. The download is itself an event."""
    if not can_view_audit_log(ctx.role):
        raise forbidden()
    params: dict[str, object] = {"n": CSV_ROWS + 1}
    cond = "e.tenant_id = app_tenant()"
    if action:
        cond += " AND e.action = :a"
        params["a"] = action
    rows = (
        await db.execute(
            text(
                "SELECT e.created_at, u.email, e.actor_id, e.action, e.resource_type,"
                " e.resource_id, e.outcome, e.correlation_id, e.detail FROM audit_events e"
                " LEFT JOIN users u ON u.id = e.actor_id"
                f" WHERE {cond} ORDER BY e.created_at DESC, e.id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "time",
            "actor_email",
            "actor_id",
            "action",
            "resource_type",
            "resource_id",
            "outcome",
            "reference",
            "detail",
        ]
    )
    for r in rows[:CSV_ROWS]:
        writer.writerow(
            [_cell(v) for v in (r[0].isoformat(), *r[1:8], json.dumps(r[8], sort_keys=True))]
        )
    if len(rows) > CSV_ROWS:
        writer.writerow([f"Only the newest {CSV_ROWS} events are in this file."])
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="audit.export",
        resource_type="audit",
        correlation_id=ctx.request_id,
        detail={"rows": min(len(rows), CSV_ROWS), **({"action": action} if action else {})},
    )
    return Response(
        content=out.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": 'attachment; filename="atlas-audit.csv"'},
    )
