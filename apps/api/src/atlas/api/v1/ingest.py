"""Uploads, versions, reprocessing and the ingestion queue view."""

import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import PurePath
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas import holds, quotas
from atlas.api.v1.documents import require_not_synced
from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context, get_engine
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_create_document, can_read_content_by_role
from atlas.config import get_settings
from atlas.db.session import request_session
from atlas.errors import ProblemError, forbidden, not_found
from atlas.ingestion.fetcher import Fetcher, FetchError
from atlas.ingestion.parsers import (
    PARSER_VERSION,
    ParseError,
    detect_mime,
    html_title,
    safe_filename,
)
from atlas.ingestion.runtime import Runtime

router = APIRouter(tags=["ingestion"])


def get_runtime(request: Request) -> Runtime:
    rt: Runtime = request.app.state.runtime
    return rt


class VersionOut(BaseModel):
    id: uuid.UUID
    version_number: int
    filename: str
    size_bytes: int
    status: str
    is_current: bool
    created_at: datetime
    job_status: str | None
    error_code: str | None
    error_message: str | None
    source_url: str | None = None
    fetched_at: datetime | None = None
    # Sentences about pages that could not be read.
    notes: list[str] = []
    # Read by an older parser than the one running now, so processing again may find more.
    parser_outdated: bool = False
    # The vision model that wrote descriptions of pictures in this version, if any did.
    description_model: str | None = None


class UploadOut(BaseModel):
    document_id: uuid.UUID
    version_id: uuid.UUID
    job_id: uuid.UUID
    version_number: int
    status: str = "queued"


async def _read_capped(file: UploadFile, limit: int) -> bytes:
    """Read the upload without ever holding more than limit + one block in memory."""
    chunks: list[bytes] = []
    total = 0
    while block := await file.read(64 * 1024):
        total += len(block)
        if total > limit:
            raise ProblemError(
                413,
                "file_too_large",
                "File too large",
                f"Files are limited to {limit // (1024 * 1024)} MB.",
            )
        chunks.append(block)
    return b"".join(chunks)


async def _accept(file: UploadFile) -> tuple[str, str, bytes]:
    name = safe_filename(file.filename or "upload")
    data = await _read_capped(file, get_settings().max_upload_bytes)
    try:
        mime = detect_mime(name, data)
    except ParseError as exc:
        raise ProblemError(422, exc.code, "Unsupported file", exc.message) from exc
    return name, mime, data


async def add_version(
    db: AsyncSession,
    rt: Runtime,
    ctx: RequestContext,
    document_id: uuid.UUID,
    name: str,
    mime: str,
    data: bytes,
    source_url: str | None = None,
) -> UploadOut:
    # Also keeps a delete or a hold from slipping in between this check and the new version.
    await holds.require_free(db, document_id, adding_a_file=True)
    digest = hashlib.sha256(data).hexdigest()
    dup = (
        await db.execute(
            text(
                "SELECT version_number FROM document_versions WHERE document_id = :d"
                " AND content_hash = :h AND tenant_id = app_tenant()"
            ),
            {"d": document_id, "h": digest},
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise ProblemError(
            409,
            "duplicate_content",
            "Duplicate file",
            f"This exact file is already version {dup} of the document.",
        )
    number = (
        await db.execute(
            text(
                "SELECT coalesce(max(version_number), 0) + 1 FROM document_versions"
                " WHERE document_id = :d AND tenant_id = app_tenant()"
            ),
            {"d": document_id},
        )
    ).scalar_one()
    version_id = uuid.uuid4()
    key = f"{ctx.tenant_id}/{document_id}/{version_id}/original"
    await rt.store.put(key, data, mime)
    try:
        await db.execute(
            text(
                "INSERT INTO document_versions (id, tenant_id, document_id, version_number,"
                " filename, mime_type, size_bytes, content_hash, storage_key, created_by,"
                " source_url, fetched_at, sealed)"
                " VALUES (:v, app_tenant(), :d, :n, :f, :m, :s, :h, :k, app_user(), :u,"
                " CASE WHEN CAST(:u AS text) IS NULL THEN NULL ELSE now() END, :sealed)"
            ),
            {
                "v": version_id,
                "d": document_id,
                "n": number,
                "f": name,
                "m": mime,
                "s": len(data),
                "h": digest,
                "k": key,
                "u": source_url,
                "sealed": rt.store.sealing,
            },
        )
        await quotas.require_room(db, new_document=number == 1)
        job_id = (
            await db.execute(
                text(
                    "INSERT INTO ingestion_jobs (tenant_id, document_id, version_id)"
                    " VALUES (app_tenant(), :d, :v) RETURNING id"
                ),
                {"d": document_id, "v": version_id},
            )
        ).scalar_one()
        await audit_in(
            db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.user_id,
            action="document.version_upload",
            resource_type="document",
            resource_id=str(document_id),
            correlation_id=ctx.request_id,
            detail={
                "version": number,
                "size_bytes": len(data),
                **({"source": _where(source_url)} if source_url else {}),
            },
        )
    except Exception:
        await rt.store.delete(key)
        raise
    return UploadOut(
        document_id=document_id, version_id=version_id, job_id=job_id, version_number=number
    )


def _without_query(url: str) -> str:
    p = urlsplit(url)
    return p._replace(query="", fragment="").geturl()


def _where(url: str) -> str:
    """The host only. A path names files and a query string can carry a token, and neither
    belongs in a log that outlives the document."""
    return (urlsplit(url).hostname or "")[:300]


async def _create_document(db: AsyncSession, ctx: RequestContext, title: str) -> uuid.UUID:
    doc_title = title.strip()[:300] or "Untitled"
    document_id: uuid.UUID = (
        await db.execute(
            text(
                "INSERT INTO documents (tenant_id, title, owner_id)"
                " VALUES (app_tenant(), :t, app_user()) RETURNING id"
            ),
            {"t": doc_title},
        )
    ).scalar_one()
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.create",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
    )
    return document_id


@router.post("/documents/upload", response_model=UploadOut, status_code=202)
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    title: str | None = Form(None, max_length=300),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    rt: Runtime = Depends(get_runtime),
) -> UploadOut:
    """Create a document from a file. It is private to the uploader until they share it."""
    if not can_create_document(ctx.role):
        raise forbidden()
    name, mime, data = await _accept(file)
    document_id = await _create_document(db, ctx, title or PurePath(name).stem)
    out = await add_version(db, rt, ctx, document_id, name, mime, data)
    # Runs after the response, which is after the transaction committed.
    background.add_task(rt.dispatch, ctx.tenant_id, out.job_id)
    return out


async def manageable(db: AsyncSession, ctx: RequestContext, document_id: uuid.UUID) -> None:
    """Changing content needs ownership or a manage grant. Role alone is not enough."""
    if not can_read_content_by_role(ctx.role):
        raise not_found("document", audit=True)
    r = (
        await db.execute(
            text(
                f"SELECT {acl_sql.CAN_MANAGE}, {acl_sql.CAN_READ} FROM documents d"
                " WHERE d.id = :i AND d.tenant_id = app_tenant() AND d.status <> 'deleted'"
            ),
            {"i": document_id},
        )
    ).first()
    if r is None or not r[1]:
        raise not_found("document", audit=True)
    if not r[0]:
        raise forbidden("You can read this document but not change it.")


@router.post("/documents/{document_id}/versions", response_model=UploadOut, status_code=202)
async def upload_version(
    document_id: uuid.UUID,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    rt: Runtime = Depends(get_runtime),
) -> UploadOut:
    await manageable(db, ctx, document_id)
    await require_not_synced(db, document_id)
    name, mime, data = await _accept(file)
    out = await add_version(db, rt, ctx, document_id, name, mime, data)
    background.add_task(rt.dispatch, ctx.tenant_id, out.job_id)
    return out


# ---------------------------------------------------------------------------------------------
# Documents made from a web address. The fetch can take seconds, so no database connection is
# held while it runs: the role is checked in one short transaction, the page is fetched with no
# connection, and a new transaction checks again and writes.
# ---------------------------------------------------------------------------------------------

_fetching: dict[uuid.UUID, int] = {}


@asynccontextmanager
async def _fetch_slot(user_id: uuid.UUID) -> AsyncIterator[None]:
    """A few fetches per person at a time, so a handful of slow sites cannot tie up the server."""
    limit = get_settings().url_max_fetches_per_user
    if _fetching.get(user_id, 0) >= limit:
        raise ProblemError(
            429,
            "too_many_fetches",
            "Too many pages at once",
            "Wait for your other web addresses to finish, then try again.",
            headers={"Retry-After": "10"},
        )
    _fetching[user_id] = _fetching.get(user_id, 0) + 1
    try:
        yield
    finally:
        _fetching[user_id] -= 1
        if _fetching[user_id] <= 0:
            del _fetching[user_id]


async def _fetch_page(
    rt: Runtime, ctx: RequestContext, url: str
) -> tuple[str, str, bytes, str, str]:
    """Fetch and validate. Returns file name, mime type, bytes, final address and page title."""
    settings = get_settings()
    if not settings.url_ingest_enabled:
        raise ProblemError(
            403,
            "url_ingest_disabled",
            "Web addresses are off",
            "This server does not fetch web addresses.",
        )
    fetcher = rt.fetcher or Fetcher(settings)
    async with _fetch_slot(ctx.user_id):
        try:
            got = await fetcher.fetch(url)
        except FetchError as exc:
            raise ProblemError(
                exc.status, exc.code, "Could not fetch the address", exc.message
            ) from exc
    try:
        mime = detect_mime(got.filename, got.data)
    except ParseError as exc:
        raise ProblemError(422, exc.code, "Unsupported file", exc.message) from exc
    title = (html_title(got.data) if mime == "text/html" else None) or ""
    return got.filename, mime, got.data, got.requested, title


async def _require_role(db: AsyncSession, ctx: RequestContext) -> None:
    """The caller's role at the moment of writing, in case it changed while the page loaded."""
    role = (
        await db.execute(
            text(
                "SELECT role FROM tenant_memberships"
                " WHERE tenant_id = app_tenant() AND user_id = app_user() AND status = 'active'"
            )
        )
    ).scalar_one_or_none()
    if role is None or not can_create_document(role):
        raise ProblemError(403, "forbidden", "Forbidden", "You do not have permission to do this.")


class FromUrlIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    title: str | None = Field(None, max_length=300)


@router.post("/documents/from-url", response_model=UploadOut, status_code=202)
async def create_from_url(
    body: FromUrlIn,
    background: BackgroundTasks,
    ctx: RequestContext = Depends(get_context),
    engine: AsyncEngine = Depends(get_engine),
    rt: Runtime = Depends(get_runtime),
) -> UploadOut:
    """Create a document from a web page or file at a public address."""
    if not can_create_document(ctx.role):
        raise forbidden()
    name, mime, data, address, page_title = await _fetch_page(rt, ctx, body.url)
    title = body.title or page_title or PurePath(name).stem
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        await _require_role(db, ctx)
        document_id = await _create_document(db, ctx, title)
        out = await add_version(db, rt, ctx, document_id, name, mime, data, address)
    background.add_task(rt.dispatch, ctx.tenant_id, out.job_id)
    return out


class RefreshOut(BaseModel):
    changed: bool
    version_number: int
    is_current: bool
    # pending, ready or failed: how the matching or new version stands
    version_status: str
    upload: UploadOut | None = None


@router.post("/documents/{document_id}/refresh-source", response_model=RefreshOut)
async def refresh_source(
    document_id: uuid.UUID,
    background: BackgroundTasks,
    ctx: RequestContext = Depends(get_context),
    engine: AsyncEngine = Depends(get_engine),
    rt: Runtime = Depends(get_runtime),
) -> RefreshOut:
    """Fetch the document's web address again. An unchanged page creates no new version."""
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        await manageable(db, ctx, document_id)
        url = (
            await db.execute(
                text(
                    "SELECT source_url FROM document_versions WHERE document_id = :d"
                    " AND tenant_id = app_tenant() AND source_url IS NOT NULL"
                    " ORDER BY version_number DESC LIMIT 1"
                ),
                {"d": document_id},
            )
        ).scalar_one_or_none()
    if url is None:
        raise ProblemError(
            422,
            "no_source_address",
            "No web address",
            "This document was not made from a web address.",
        )
    name, mime, data, address, _ = await _fetch_page(rt, ctx, url)
    digest = hashlib.sha256(data).hexdigest()
    async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as db:
        await manageable(db, ctx, document_id)
        same = (
            await db.execute(
                text(
                    "SELECT v.id, v.version_number, v.id = d.current_version_id, v.status"
                    " FROM document_versions v JOIN documents d ON d.id = v.document_id"
                    " WHERE v.document_id = :d AND v.content_hash = :h"
                    " AND v.tenant_id = app_tenant()"
                ),
                {"d": document_id, "h": digest},
            )
        ).first()
        if same is not None:
            await db.execute(
                text("UPDATE document_versions SET fetched_at = now() WHERE id = :v"),
                {"v": same[0]},
            )
            return RefreshOut(
                changed=False,
                version_number=same[1],
                is_current=bool(same[2]),
                version_status=same[3],
            )
        out = await add_version(db, rt, ctx, document_id, name, mime, data, address)
    background.add_task(rt.dispatch, ctx.tenant_id, out.job_id)
    # The new version is not current until it has been processed.
    return RefreshOut(
        changed=True,
        version_number=out.version_number,
        is_current=False,
        version_status="pending",
        upload=out,
    )


@router.get("/documents/{document_id}/versions", response_model=list[VersionOut])
async def list_versions(
    document_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[VersionOut]:
    if not can_read_content_by_role(ctx.role):
        raise not_found("document", audit=True)
    rows = (
        await db.execute(
            text(
                "SELECT v.id, v.version_number, v.filename, v.size_bytes, v.status,"
                " v.id = d.current_version_id, v.created_at, j.status, j.error_code,"
                " j.error_message, v.source_url, v.fetched_at, v.parse_notes, v.parser_version,"
                " v.mime_type, v.description_model, "
                + acl_sql.CAN_MANAGE
                + " FROM document_versions v JOIN documents d ON d.id = v.document_id"
                " LEFT JOIN ingestion_jobs j ON j.version_id = v.id"
                f" WHERE d.id = :i AND d.tenant_id = app_tenant() AND d.status <> 'deleted'"
                f" AND {acl_sql.CAN_READ} ORDER BY v.version_number DESC"
            ),
            {"i": document_id},
        )
    ).all()
    if not rows:
        exists = (
            await db.execute(
                text(
                    f"SELECT 1 FROM documents d WHERE d.id = :i AND d.tenant_id = app_tenant()"
                    f" AND d.status <> 'deleted' AND {acl_sql.CAN_READ}"
                ),
                {"i": document_id},
            )
        ).first()
        if exists is None:
            raise not_found("document", audit=True)
    return [
        VersionOut(
            id=r[0],
            version_number=r[1],
            filename=r[2],
            size_bytes=r[3],
            status=r[4],
            is_current=bool(r[5]),
            created_at=r[6],
            job_status=r[7],
            error_code=r[8],
            error_message=r[9],
            # A query string can hold a token, so only people who manage the document see it.
            source_url=r[10] if r[16] or not r[10] else _without_query(r[10]),
            fetched_at=r[11],
            notes=(r[12] or "").splitlines(),
            # Only PDFs can hold scanned pages the earlier reader skipped.
            description_model=r[15],
            parser_outdated=(
                r[4] == "ready" and r[14] == "application/pdf" and r[13] != PARSER_VERSION
            ),
        )
        for r in rows
    ]


async def _newest_job(db: AsyncSession, document_id: uuid.UUID) -> Any:
    """Version id, number, job id and whether a worker has it, for the newest file."""
    return (
        await db.execute(
            text(
                "SELECT v.id, v.version_number, j.id,"
                " (j.status = 'running' AND j.locked_until > now())"
                " FROM document_versions v"
                " JOIN ingestion_jobs j ON j.version_id = v.id WHERE v.document_id = :d"
                " AND v.tenant_id = app_tenant() ORDER BY v.version_number DESC LIMIT 1"
            ),
            {"d": document_id},
        )
    ).first()


async def _requeue(
    db: AsyncSession, document_id: uuid.UUID, version_id: uuid.UUID, job_id: uuid.UUID
) -> None:
    await db.execute(
        text(
            "UPDATE ingestion_jobs SET status = 'queued', attempt_count = 0, error_code = NULL,"
            " error_message = NULL, locked_until = NULL, finished_at = NULL, updated_at = now()"
            " WHERE id = :j AND tenant_id = app_tenant()"
        ),
        {"j": job_id},
    )
    await db.execute(
        text(
            "UPDATE document_versions SET status = 'pending' WHERE id = :v"
            " AND tenant_id = app_tenant()"
            " AND id IS DISTINCT FROM (SELECT current_version_id FROM documents WHERE id = :d)"
        ),
        {"v": version_id, "d": document_id},
    )


async def requeue_newest(db: AsyncSession, document_id: uuid.UUID) -> uuid.UUID | None:
    """Put the newest file back in the queue. Returns the job to send, or None if there is no
    file or a worker has it. Refused while a legal hold covers the document."""
    await holds.require_free(db, document_id)
    r = await _newest_job(db, document_id)
    if r is None or r[3]:
        return None
    await _requeue(db, document_id, r[0], r[2])
    job_id: uuid.UUID = r[2]
    return job_id


@router.post("/documents/{document_id}/reprocess", response_model=UploadOut, status_code=202)
async def reprocess(
    document_id: uuid.UUID,
    background: BackgroundTasks,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    rt: Runtime = Depends(get_runtime),
) -> UploadOut:
    """Run the newest version through the pipeline again, for example after a failure."""
    await manageable(db, ctx, document_id)
    await holds.require_free(db, document_id)
    r = await _newest_job(db, document_id)
    if r is None:
        raise ProblemError(
            409, "no_file", "Nothing to process", "This document has no uploaded file."
        )
    if r[3]:
        raise ProblemError(
            409, "still_processing", "Still processing", "This file is being processed right now."
        )
    await _requeue(db, document_id, r[0], r[2])
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.reprocess",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
    )
    background.add_task(rt.dispatch, ctx.tenant_id, r[2])
    return UploadOut(document_id=document_id, version_id=r[0], job_id=r[2], version_number=r[1])


class JobOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    filename: str
    version_number: int
    status: str
    attempt_count: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


@router.get("/ingestion/jobs", response_model=list[JobOut])
async def list_jobs(
    limit: int = Query(50, ge=1, le=100),
    status: str | None = Query(None, pattern="^(queued|running|succeeded|failed)$"),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[JobOut]:
    """Processing status. Admins see every job (titles and file names only); knowledge
    managers see the jobs for documents they own."""
    if ctx.role not in ("admin", "knowledge_manager"):
        raise forbidden()
    where = "j.tenant_id = app_tenant() AND d.status <> 'deleted'"
    if ctx.role != "admin":
        where += " AND " + acl_sql.owns("d")
    params: dict[str, object] = {"n": limit}
    if status:
        where += " AND j.status = :s"
        params["s"] = status
    rows = (
        await db.execute(
            text(
                "SELECT j.id, j.document_id, d.title, v.filename, v.version_number, j.status,"
                " j.attempt_count, j.error_code, j.error_message, j.created_at, j.finished_at"
                " FROM ingestion_jobs j JOIN documents d ON d.id = j.document_id"
                " JOIN document_versions v ON v.id = j.version_id"
                f" WHERE {where} ORDER BY j.created_at DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    return [
        JobOut(
            id=r[0],
            document_id=r[1],
            document_title=r[2],
            filename=r[3],
            version_number=r[4],
            status=r[5],
            attempt_count=r[6],
            error_code=r[7],
            error_message=r[8],
            created_at=r[9],
            finished_at=r[10],
        )
        for r in rows
    ]
