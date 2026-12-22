import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.pagination import decode_cursor, encode_cursor
from atlas.auth.deps import RequestContext, get_context, get_db
from atlas.authz.policy import can_view_audit_log
from atlas.errors import forbidden

router = APIRouter(prefix="/admin", tags=["audit"])


class AuditEventOut(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None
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
    db: AsyncSession = Depends(get_db),
) -> AuditPage:
    if not can_view_audit_log(ctx.role):
        raise forbidden()
    params: dict[str, object] = {"n": limit + 1}
    cond = "tenant_id = app_tenant()"
    if action:
        cond += " AND action = :a"
        params["a"] = action
    after = decode_cursor(cursor)
    if after:
        cond += " AND (created_at, id) < (:ts, :cid)"
        params.update(ts=after[0], cid=after[1])
    rows = (
        await db.execute(
            text(
                "SELECT id, actor_id, action, resource_type, resource_id, outcome, correlation_id,"
                f" detail, created_at FROM audit_events WHERE {cond}"
                " ORDER BY created_at DESC, id DESC LIMIT :n"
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
        )
        for r in rows[:limit]
    ]
    nxt = encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit else None
    return AuditPage(items=items, next_cursor=nxt)
