import re
import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas import holds
from atlas.api.pagination import decode_cursor, encode_cursor
from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz import documents as acl_sql
from atlas.authz.policy import (
    can_create_document,
    can_manage_workspace,
    can_read_content_by_role,
    can_view_document_metadata_admin,
)
from atlas.errors import ProblemError, forbidden, not_found
from atlas.ingestion.outbox import notify_index
from atlas.ingestion.parsers import locator_label
from atlas.rag import certified, reports

router = APIRouter(tags=["documents"])


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)


class ReplacedByOut(BaseModel):
    id: uuid.UUID
    title: str


class DocumentOut(BaseModel):
    id: uuid.UUID
    title: str
    owner_id: uuid.UUID
    owner_email: str
    status: str
    created_at: datetime
    filename: str | None = None
    # State of the newest upload: none (no file yet), pending, ready or failed.
    ingest_status: str = "none"
    searchable: bool = False
    # Whether the caller owns the document or holds a manage grant (content controls).
    can_manage: bool = False
    review_by: date | None = None
    review_overdue: bool = False
    # An admin has put a legal hold on it, so it can't be deleted or changed.
    held: bool = False
    # Set only for a reader of the newer document. To everyone else it is simply absent.
    replaced_by: ReplacedByOut | None = None


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    next_cursor: str | None


def _row(r: Sequence[Any]) -> DocumentOut:
    return DocumentOut(
        id=r[0],
        title=r[1],
        owner_id=r[2],
        status=r[3],
        created_at=r[4],
        owner_email=r[5],
        filename=r[6],
        ingest_status=r[7] or "none",
        searchable=bool(r[8]),
        can_manage=bool(r[9]),
        review_by=r[10],
        review_overdue=bool(r[11]),
        replaced_by=None if r[12] is None else ReplacedByOut(id=r[12], title=r[13]),
        held=bool(r[14]),
    )


_LATEST = (
    "SELECT {c} FROM document_versions v WHERE v.document_id = d.id"
    " ORDER BY v.version_number DESC LIMIT 1"
)
_REPLACEMENT = (
    "SELECT newer.{c} FROM documents newer WHERE newer.id = d.replaced_by"
    " AND newer.tenant_id = d.tenant_id AND newer.status = 'active' AND "
    + acl_sql.can_read("newer")
)
_COLS = (
    "d.id, d.title, d.owner_id, d.status, d.created_at, o.email,"
    f" ({_LATEST.format(c='v.filename')}), ({_LATEST.format(c='v.status')}),"
    f" d.current_version_id IS NOT NULL, {acl_sql.CAN_MANAGE},"
    f" d.review_by, {acl_sql.OVERDUE},"
    f" ({_REPLACEMENT.format(c='id')}), ({_REPLACEMENT.format(c='title')}),"
    " d.held_at IS NOT NULL"
)
_FROM = "documents d JOIN users o ON o.id = d.owner_id"


async def _fetch(db: AsyncSession, document_id: uuid.UUID) -> DocumentOut:
    r = (
        await db.execute(
            text(f"SELECT {_COLS} FROM {_FROM} WHERE d.id = :i AND d.tenant_id = app_tenant()"),
            {"i": document_id},
        )
    ).one()
    return _row(r)


@router.post("/documents", response_model=DocumentOut, status_code=201)
async def create_document(
    body: DocumentIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> DocumentOut:
    if not can_create_document(ctx.role):
        raise forbidden()
    new_id = (
        await db.execute(
            text(
                "INSERT INTO documents (tenant_id, title, owner_id)"
                " VALUES (app_tenant(), :t, app_user()) RETURNING id"
            ),
            {"t": body.title.strip()},
        )
    ).scalar_one()
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.create",
        resource_type="document",
        resource_id=str(new_id),
        correlation_id=ctx.request_id,
    )
    return await _fetch(db, new_id)


async def _page(
    db: AsyncSession,
    where: str,
    limit: int,
    cursor: str | None,
    extra: dict[str, object] | None = None,
) -> DocumentPage:
    after = decode_cursor(cursor)
    params: dict[str, object] = {"n": limit + 1, **(extra or {})}
    cond = f"d.tenant_id = app_tenant() AND d.status <> 'deleted' AND {where}"
    if after:
        cond += " AND (d.created_at, d.id) < (:ts, :cid)"
        params.update(ts=after[0], cid=after[1])
    rows = (
        await db.execute(
            text(
                f"SELECT {_COLS} FROM {_FROM} WHERE {cond}"
                " ORDER BY d.created_at DESC, d.id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    items = [_row(r) for r in rows[:limit]]
    nxt = encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit else None
    return DocumentPage(items=items, next_cursor=nxt)


@router.get("/documents", response_model=DocumentPage)
async def list_documents(
    limit: int = Query(50, ge=1, le=100),
    cursor: str | None = None,
    q: str | None = Query(None, max_length=200),
    collection_id: uuid.UUID | None = None,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> DocumentPage:
    """Documents the caller may read. Auditors read no content, so they get an empty list.

    `q` matches part of a title. `collection_id` narrows to one collection; a collection the
    caller cannot see holds nothing they can read, so it answers like one that does not exist."""
    if not can_read_content_by_role(ctx.role):
        return DocumentPage(items=[], next_cursor=None)
    where = acl_sql.CAN_READ
    extra: dict[str, object] = {}
    if q and q.strip():
        escaped = re.sub(r"([\\%_])", r"\\\1", q.strip())
        where += " AND d.title ILIKE :q"
        extra["q"] = f"%{escaped}%"
    if collection_id is not None:
        where += (
            " AND EXISTS (SELECT 1 FROM collection_documents cd WHERE cd.document_id = d.id"
            " AND cd.tenant_id = d.tenant_id AND cd.collection_id = :col)"
        )
        extra["col"] = collection_id
    return await _page(db, where, limit, cursor, extra)


@router.get("/admin/documents", response_model=DocumentPage)
async def list_documents_metadata(
    limit: int = Query(50, ge=1, le=100),
    cursor: str | None = None,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> DocumentPage:
    """Metadata only (title, owner, status) for admins and auditors. No content, no ACL detail."""
    if not can_view_document_metadata_admin(ctx.role):
        raise forbidden()
    return await _page(db, "TRUE", limit, cursor)


async def _load(db: AsyncSession, ctx: RequestContext, document_id: uuid.UUID) -> DocumentOut:
    """Content access: 404 unless the caller's role allows content and an ACL grant or ownership
    gives them read. Role alone never opens a document, not even for admins."""
    if not can_read_content_by_role(ctx.role):
        raise not_found("document", audit=True)
    r = (
        await db.execute(
            text(
                f"SELECT {_COLS} FROM {_FROM}"
                f" WHERE d.id = :i AND d.tenant_id = app_tenant() AND d.status <> 'deleted'"
                f" AND {acl_sql.CAN_READ}"
            ),
            {"i": document_id},
        )
    ).first()
    if r is None:
        raise not_found("document", audit=True)
    return _row(r)


async def _load_for_access(
    db: AsyncSession,
    ctx: RequestContext,
    document_id: uuid.UUID,
    *,
    level: Literal["view", "manage"],
) -> tuple[DocumentOut, bool]:
    """Access-management view of a document, returning it and whether the caller owns it.

    Admins manage access by role, without needing to read the content. Auditors may view who has
    access (access decisions) but never change it. Everyone else needs ownership or a manage
    grant. A caller who can read but not manage gets 403, since they already know it exists;
    anyone else gets 404.
    """
    r = (
        await db.execute(
            text(
                f"SELECT {_COLS}, {acl_sql.CAN_MANAGE}, {acl_sql.CAN_READ},"
                f" d.owner_id = app_user() FROM {_FROM}"
                " WHERE d.id = :i AND d.tenant_id = app_tenant() AND d.status <> 'deleted'"
            ),
            {"i": document_id},
        )
    ).first()
    if r is None:
        raise not_found("document", audit=True)
    content_ok = can_read_content_by_role(ctx.role)
    can_manage = bool(r[-3]) and content_ok
    can_read = bool(r[-2]) and content_ok
    allowed = (
        can_manage or can_manage_workspace(ctx.role) or (level == "view" and ctx.role == "auditor")
    )
    if not allowed:
        if can_read:
            raise forbidden("You can read this document but not manage it.")
        raise not_found("document", audit=True)
    return _row(r), bool(r[-1])


@router.get("/documents/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> DocumentOut:
    return await _load(db, ctx, document_id)


class PassageOut(BaseModel):
    chunk_id: uuid.UUID
    ordinal: int
    section: str | None
    page: int | None
    text: str
    extraction: str | None = None


class ExtractedTextOut(BaseModel):
    version_id: uuid.UUID
    version_number: int
    filename: str
    mime_type: str
    # What `page` means for this file: page, slide, sheet, table, email, file or section.
    locator: str
    total: int
    # Sentences about what could not be read, such as scanned pages that were skipped.
    notes: list[str] = []
    passages: list[PassageOut]


@router.get("/documents/{document_id}/text", response_model=ExtractedTextOut)
async def extracted_text(
    document_id: uuid.UUID,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> ExtractedTextOut:
    """The passages stored for the current version, in order, so people can see what was read.

    This is document content, so it needs what search needs: a role that may read content (not an
    auditor) and a grant or ownership on the document. An admin with no grant gets 404. Passages
    of older versions are deleted when a newer one becomes current, so only the current version
    can be shown.
    """
    await _load(db, ctx, document_id)  # role and read checks; 404 for anyone not allowed
    head = (
        await db.execute(
            text(
                "SELECT v.id, v.version_number, v.filename, v.mime_type, v.parse_notes"
                " FROM documents d"
                " JOIN document_versions v ON v.id = d.current_version_id"
                " WHERE d.id = :i AND d.tenant_id = app_tenant()"
            ),
            {"i": document_id},
        )
    ).first()
    if head is None:
        raise ProblemError(
            409, "not_ready", "Not ready", "This document has no readable version yet."
        )
    total = (
        await db.execute(
            text("SELECT count(*) FROM chunks WHERE version_id = :v AND tenant_id = app_tenant()"),
            {"v": head[0]},
        )
    ).scalar_one()
    rows = (
        await db.execute(
            text(
                "SELECT ordinal, section, page, text, extraction, id FROM chunks"
                " WHERE version_id = :v AND tenant_id = app_tenant()"
                " ORDER BY ordinal OFFSET :o LIMIT :n"
            ),
            {"v": head[0], "o": offset, "n": limit},
        )
    ).all()
    return ExtractedTextOut(
        version_id=head[0],
        version_number=head[1],
        filename=head[2],
        mime_type=head[3],
        locator=locator_label(head[3]),
        total=total,
        notes=(head[4] or "").splitlines(),
        passages=[
            PassageOut(
                chunk_id=r[5], ordinal=r[0], section=r[1], page=r[2], text=r[3], extraction=r[4]
            )
            for r in rows
        ],
    )


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: uuid.UUID,
    purge: bool = Query(False, description="Remove it for good at once. Owner or admin."),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    """The document stops being found at once. The maintenance service removes its files and
    text for good after the workspace's waiting time, or right away with `purge`."""
    _doc, is_owner = await _load_for_access(db, ctx, document_id, level="manage")
    if purge and not (is_owner or can_manage_workspace(ctx.role)):
        raise forbidden("Only the owner or an admin can purge a document.")
    await holds.require_free(db, document_id)
    await notify_index(db, [document_id], "delete_document")
    # The row first: the update waits for anyone certifying from this document.
    await db.execute(
        text(
            "UPDATE documents SET status = 'deleted', deleted_at = now(),"
            " purge_requested_at = CASE WHEN :purge THEN now() END"
            " WHERE id = :i AND tenant_id = app_tenant()"
        ),
        {"i": document_id, "purge": purge},
    )
    for gone in await certified.forget_document(db, document_id):
        await audit_in(
            db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.user_id,
            action="certified.delete",
            resource_type="certified_answer",
            resource_id=str(gone),
            correlation_id=ctx.request_id,
        )
    await reports.forget_document(db, document_id)
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.delete",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
        detail={"purge": "at once"} if purge else None,
    )


@router.post("/documents/{document_id}/purge", status_code=202)
async def request_purge(
    document_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    """Purge a deleted document without waiting. It happens within moments, in the background."""
    found = (
        await db.execute(
            text(
                "SELECT owner_id = app_user() FROM documents WHERE id = :i"
                " AND tenant_id = app_tenant() AND status = 'deleted' AND purged_at IS NULL"
            ),
            {"i": document_id},
        )
    ).first()
    owns = found is not None and bool(found[0]) and can_read_content_by_role(ctx.role)
    if found is None or not (owns or can_manage_workspace(ctx.role)):
        raise not_found("document", audit=True)
    await holds.require_free(db, document_id, deleted_too=True)
    await db.execute(
        text(
            "UPDATE documents SET purge_requested_at = now()"
            " WHERE id = :i AND tenant_id = app_tenant()"
        ),
        {"i": document_id},
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.purge_request",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
    )


class HoldIn(BaseModel):
    held: bool


@router.put("/documents/{document_id}/hold", status_code=204)
async def set_hold(
    document_id: uuid.UUID,
    body: HoldIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    """A legal hold: nothing of the document is destroyed until an admin lifts it."""
    if not can_manage_workspace(ctx.role):
        raise forbidden()
    found = (
        await db.execute(
            text(
                "SELECT 1 FROM documents WHERE id = :i AND tenant_id = app_tenant()"
                " AND purged_at IS NULL FOR NO KEY UPDATE"
            ),
            {"i": document_id},
        )
    ).first()
    if found is None:
        raise not_found("document")
    if body.held:
        busy = (
            await db.execute(
                text(
                    "SELECT 1 FROM ingestion_jobs WHERE document_id = :i"
                    " AND tenant_id = app_tenant() AND status IN ('queued', 'running')"
                ),
                {"i": document_id},
            )
        ).first()
        if busy is not None:  # the job would replace the passages the hold is meant to keep
            raise ProblemError(
                409,
                "still_processing",
                "Still processing",
                "A file of this document is being processed. Try again when it has finished.",
            )
    await db.execute(
        text(
            "UPDATE documents SET held_at = CASE WHEN :held THEN coalesce(held_at, now()) END"
            " WHERE id = :i AND tenant_id = app_tenant()"
        ),
        {"i": document_id, "held": body.held},
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.hold" if body.held else "document.release",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
    )


class Grant(BaseModel):
    principal_type: Literal["user", "group", "workspace"]
    principal_id: uuid.UUID | None = None
    permission: Literal["read", "manage"]


class AclIn(BaseModel):
    grants: list[Grant] = Field(max_length=200)


class GrantOut(BaseModel):
    principal_type: str
    principal_id: uuid.UUID
    permission: str


@router.get("/documents/{document_id}/acl", response_model=list[GrantOut])
async def get_acl(
    document_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[GrantOut]:
    await _load_for_access(db, ctx, document_id, level="view")
    rows = (
        await db.execute(
            text(
                "SELECT principal_type, principal_id, permission FROM document_acl"
                " WHERE document_id = :i AND tenant_id = app_tenant()"
                " ORDER BY principal_type, permission"
            ),
            {"i": document_id},
        )
    ).all()
    return [GrantOut(principal_type=r[0], principal_id=r[1], permission=r[2]) for r in rows]


@router.put("/documents/{document_id}/acl", response_model=list[GrantOut])
async def set_acl(
    document_id: uuid.UUID,
    body: AclIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[GrantOut]:
    """Replace the document's grants. Allow-only; the owner always has full access."""
    _, is_owner = await _load_for_access(db, ctx, document_id, level="manage")
    resolved: set[tuple[str, uuid.UUID, str]] = set()
    for g in body.grants:
        if g.principal_type == "workspace":
            if g.permission != "read":
                raise ProblemError(
                    422, "invalid_grant", "Invalid grant", "Workspace-wide grants are read only."
                )
            resolved.add(("workspace", ctx.tenant_id, "read"))
            continue
        if g.principal_id is None:
            raise ProblemError(422, "invalid_grant", "Invalid grant", "principal_id is required.")
        if g.principal_type == "user":
            m = (
                await db.execute(
                    text(
                        "SELECT role FROM tenant_memberships WHERE tenant_id = app_tenant()"
                        " AND user_id = :u AND status = 'active'"
                    ),
                    {"u": g.principal_id},
                )
            ).scalar_one_or_none()
            if m is None:
                raise ProblemError(422, "invalid_grant", "Invalid grant", "Unknown user.")
            if not can_read_content_by_role(m):
                raise ProblemError(
                    422,
                    "invalid_grant",
                    "Invalid grant",
                    "Auditors cannot be granted content access.",
                )
        else:
            found = (
                await db.execute(
                    text("SELECT 1 FROM groups WHERE id = :g AND tenant_id = app_tenant()"),
                    {"g": g.principal_id},
                )
            ).first()
            if found is None:
                raise ProblemError(422, "invalid_grant", "Invalid grant", "Unknown group.")
        resolved.add((g.principal_type, g.principal_id, g.permission))
        # manage implies read; store only what was asked and let the predicates apply the hierarchy.
    existing = {
        (r[0], r[1], r[2])
        for r in (
            await db.execute(
                text(
                    "SELECT principal_type, principal_id, permission FROM document_acl"
                    " WHERE document_id = :i AND tenant_id = app_tenant()"
                ),
                {"i": document_id},
            )
        ).all()
    }
    # Sharing with the whole workspace is wider than any one grant, so only the owner or an
    # admin may add or remove it. A manage grantee cannot.
    had_workspace = any(g[0] == "workspace" for g in existing)
    has_workspace = any(g[0] == "workspace" for g in resolved)
    if had_workspace != has_workspace and not (is_owner or can_manage_workspace(ctx.role)):
        raise forbidden("Only the owner or an admin can change sharing with the whole workspace.")
    added = resolved - existing
    removed = existing - resolved
    await db.execute(
        text("DELETE FROM document_acl WHERE document_id = :i AND tenant_id = app_tenant()"),
        {"i": document_id},
    )
    for ptype, pid, perm in sorted(resolved, key=str):
        await db.execute(
            text(
                "INSERT INTO document_acl (tenant_id, document_id, principal_type, principal_id,"
                " permission, granted_by) VALUES (app_tenant(), :d, :pt, :pi, :pm, app_user())"
            ),
            {"d": document_id, "pt": ptype, "pi": pid, "pm": perm},
        )
    await notify_index(db, [document_id], "refresh_acl")
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.acl_change",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
        detail={
            "added": [_grant_json(g) for g in sorted(added, key=str)],
            "removed": [_grant_json(g) for g in sorted(removed, key=str)],
        },
    )
    return [
        GrantOut(principal_type=t, principal_id=i, permission=p)
        for t, i, p in sorted(resolved, key=str)
    ]


def _grant_json(g: tuple[str, uuid.UUID, str]) -> dict[str, str]:
    return {"principal_type": g[0], "principal_id": str(g[1]), "permission": g[2]}


class ReaderOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    via: list[str]


@router.get("/documents/{document_id}/effective-access", response_model=list[ReaderOut])
async def effective_access(
    document_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[ReaderOut]:
    """Who can read this document, and why. Auditors may view this but never appear in it."""
    doc, _ = await _load_for_access(db, ctx, document_id, level="view")
    rows = (
        await db.execute(
            text(
                """
                SELECT u.id, u.email, u.display_name, array_agg(DISTINCT via ORDER BY via) FROM (
                  SELECT d.owner_id AS uid, 'owner' AS via FROM documents d WHERE d.id = :d
                  UNION ALL
                  SELECT a.principal_id, 'direct' FROM document_acl a
                    WHERE a.document_id = :d AND a.principal_type = 'user'
                  UNION ALL
                  SELECT gm.user_id, 'group' FROM document_acl a
                    JOIN group_memberships gm ON gm.group_id = a.principal_id
                    WHERE a.document_id = :d AND a.principal_type = 'group'
                  UNION ALL
                  SELECT m.user_id, 'workspace' FROM document_acl a
                    JOIN tenant_memberships m ON m.tenant_id = a.tenant_id
                    WHERE a.document_id = :d AND a.principal_type = 'workspace'
                ) src
                JOIN tenant_memberships tm ON tm.user_id = src.uid AND tm.tenant_id = app_tenant()
                JOIN users u ON u.id = src.uid
                WHERE tm.status = 'active' AND tm.role <> 'auditor'
                GROUP BY u.id, u.email, u.display_name ORDER BY u.email
                """
            ),
            {"d": doc.id},
        )
    ).all()
    return [ReaderOut(user_id=r[0], email=r[1], display_name=r[2], via=list(r[3])) for r in rows]


class OwnerIn(BaseModel):
    user_id: uuid.UUID


@router.post("/documents/{document_id}/owner", response_model=DocumentOut)
async def reassign_owner(
    document_id: uuid.UUID,
    body: OwnerIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> DocumentOut:
    """Admin-only and audited. Needs no read access: it moves custody, not content."""
    if not can_manage_workspace(ctx.role):
        raise forbidden("Only workspace admins can reassign ownership.")
    target = (
        await db.execute(
            text(
                "SELECT role FROM tenant_memberships WHERE tenant_id = app_tenant()"
                " AND user_id = :u AND status = 'active'"
            ),
            {"u": body.user_id},
        )
    ).scalar_one_or_none()
    if body.user_id == ctx.user_id:
        raise ProblemError(
            422,
            "invalid_owner",
            "Invalid owner",
            "Choose someone else. To read this document yourself, grant yourself access"
            " in Sharing, which is recorded in the audit log.",
        )
    if target is None or target not in ("admin", "knowledge_manager"):
        raise ProblemError(
            422,
            "invalid_owner",
            "Invalid owner",
            "The new owner must be an admin or knowledge manager.",
        )
    updated = (
        await db.execute(
            text(
                "UPDATE documents SET owner_id = :u WHERE id = :i AND tenant_id = app_tenant()"
                " AND status <> 'deleted' RETURNING id"
            ),
            {"u": body.user_id, "i": document_id},
        )
    ).first()
    if updated is None:
        raise not_found("document")
    await notify_index(db, [document_id], "refresh_acl")
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="document.owner_reassign",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=ctx.request_id,
        detail={"new_owner": str(body.user_id)},
    )
    return await _fetch(db, document_id)
