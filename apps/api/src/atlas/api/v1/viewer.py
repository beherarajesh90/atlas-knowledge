"""The original files behind cited passages.

No database connection is held while a file is read from storage: a file can be 20 MB and the pool
is small. Permission is checked in one short transaction, the bytes are read, and a second
transaction checks again and records who got them.
"""

import math
import time
import uuid
from collections import deque
from typing import Any
from urllib.parse import quote

import structlog
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.api.v1.ingest import get_runtime
from atlas.audit import audit_in, audit_separately
from atlas.auth.deps import RequestContext, get_context, get_engine
from atlas.authz import documents as acl_sql
from atlas.authz.membership import may_read_content
from atlas.db.session import request_session
from atlas.errors import ProblemError, not_found
from atlas.ingestion.runtime import Runtime
from atlas.ingestion.storage import ObjectMissing

router = APIRouter(tags=["viewer"])
log = structlog.get_logger()

# Per person, in this process. The API runs as one process; behind several, each counts its own.
FILES_PER_MINUTE = 30
_opened: dict[uuid.UUID, deque[float]] = {}


def _take_slot(user_id: uuid.UUID) -> None:
    now = time.monotonic()
    times = _opened.setdefault(user_id, deque())
    while times and times[0] <= now - 60:
        times.popleft()
    if len(times) >= FILES_PER_MINUTE:
        wait = max(1, math.ceil(times[0] + 60 - now))
        raise ProblemError(
            429,
            "rate_limited",
            "Too many files",
            "You have opened a lot of files in the last minute. Wait a moment and try again.",
            headers={"Retry-After": str(wait)},
        )
    times.append(now)


async def _shown(db: AsyncSession, document_id: uuid.UUID, version_id: uuid.UUID) -> Any:
    """The stored file of this version, if the caller may be given it now."""
    if not await may_read_content(db):
        return None
    return (
        await db.execute(
            text(
                "SELECT v.storage_key, v.filename, v.mime_type, v.version_number"
                " FROM documents d JOIN document_versions v ON v.document_id = d.id"
                " AND v.tenant_id = d.tenant_id"
                " WHERE d.id = :d AND v.id = :v AND d.tenant_id = app_tenant()"
                f" AND {acl_sql.SHOWN_NOW}"
            ),
            {"d": document_id, "v": version_id},
        )
    ).first()


async def _refuse(engine: AsyncEngine, ctx: RequestContext, document_id: uuid.UUID) -> ProblemError:
    """Record the refusal, and answer the same way as for a document that does not exist."""
    await audit_separately(
        engine,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="access.denied",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
        detail={"method": "GET", "route": "/documents/{document_id}/file", "status": 404},
    )
    return not_found("document")


def _attachment(filename: str) -> str:
    """Always a download. The plain name is for old clients, the encoded one is the real name."""
    plain = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename)
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/documents/{document_id}/file")
async def original_file(
    document_id: uuid.UUID,
    version: uuid.UUID = Query(...),
    ctx: RequestContext = Depends(get_context),
    engine: AsyncEngine = Depends(get_engine),
    rt: Runtime = Depends(get_runtime),
) -> Response:
    """The file as it was uploaded, for the viewer to draw or for saving."""
    _take_slot(ctx.user_id)
    who = {"user_id": ctx.user_id, "tenant_id": ctx.tenant_id}
    async with request_session(engine, **who) as db:
        found = await _shown(db, document_id, version)
    if found is None:
        raise await _refuse(engine, ctx, document_id)
    try:
        data = await rt.store.get(found[0])
    except ObjectMissing:
        log.error("original_missing", document_id=str(document_id), version_id=str(version))
        raise not_found("document") from None
    async with request_session(engine, **who) as db:
        # Access can end while a large file is read.
        found = await _shown(db, document_id, version)
        if found is not None:
            await audit_in(
                db,
                tenant_id=ctx.tenant_id,
                actor_id=ctx.user_id,
                action="document.open",
                resource_type="document",
                resource_id=str(document_id),
                correlation_id=ctx.request_id,
                detail={"version_id": str(version), "version": found[3], "filename": found[1]},
            )
    if found is None:
        raise await _refuse(engine, ctx, document_id)
    return Response(
        content=data,
        # Only a PDF is named as what it is. Anything else, HTML above all, is plain bytes.
        media_type="application/pdf"
        if found[2] == "application/pdf"
        else "application/octet-stream",
        headers={"content-disposition": _attachment(found[1])},
    )
