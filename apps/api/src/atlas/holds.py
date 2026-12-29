"""Legal holds. While one is in place, nothing it covers is destroyed: a held document can't be
deleted, given a new version or purged, and a held workspace also keeps its conversations.

A document hold is on the document's row, so row locks order it against whatever would destroy
the document. A workspace hold may have no row yet, so it has its own lock: shared by everything
that destroys, exclusive while the setting is changed. It is always taken before any row lock.
"""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.errors import ProblemError, not_found

_KEY = "hashtextextended('atlas-hold:' || app_tenant()::text, 0)"
_WORKSPACE_HELD = (
    "SELECT 1 FROM tenant_settings WHERE tenant_id = app_tenant() AND held_at IS NOT NULL"
)


def _held(what: str) -> ProblemError:
    return ProblemError(
        409, "on_hold", "On hold", f"A legal hold covers {what}. An admin has to lift it first."
    )


async def share(db: AsyncSession) -> None:
    """Until this transaction ends, no workspace hold can be placed. Call before destroying."""
    await db.execute(text(f"SELECT pg_advisory_xact_lock_shared({_KEY})"))


async def exclude(db: AsyncSession) -> None:
    """Wait for whatever is destroying now, before the workspace settings are read and changed."""
    await db.execute(text(f"SELECT pg_advisory_xact_lock({_KEY})"))


async def _workspace_held(db: AsyncSession) -> bool:
    return (await db.execute(text(_WORKSPACE_HELD))).first() is not None


async def require_workspace_free(db: AsyncSession) -> None:
    await share(db)
    if await _workspace_held(db):
        raise _held("this workspace")


async def require_free(
    db: AsyncSession,
    document_id: uuid.UUID,
    *,
    adding_a_file: bool = False,
    deleted_too: bool = False,
) -> None:
    """Call before destroying anything of a document. The row stays locked until the transaction
    ends, so a hold placed at the same moment waits, or is seen here.

    adding_a_file: a workspace hold lets a document get its first file, which replaces nothing.
    deleted_too: for a purge request, which is about a document already deleted."""
    await share(db)
    found = (
        await db.execute(
            text(
                "SELECT d.held_at, EXISTS (SELECT 1 FROM document_versions v"
                " WHERE v.document_id = d.id), d.status FROM documents d"
                " WHERE d.id = :d AND d.tenant_id = app_tenant() FOR NO KEY UPDATE OF d"
            ),
            {"d": document_id},
        )
    ).first()
    if found is None or (found[2] == "deleted" and not deleted_too):
        raise not_found("document")
    if found[0] is not None:
        raise _held("this document")
    if adding_a_file and not found[1]:
        return
    if await _workspace_held(db):
        raise _held("this workspace")


async def blocks_replacing(db: AsyncSession, document_id: uuid.UUID) -> bool:
    """For a worker: whether processing now would replace passages that a hold keeps. Only the
    current file's passages count, so a first file that fails and is retried replaces nothing. A
    file the malware scanner rejected is no longer current, and its passages are still kept."""
    await share(db)
    found = (
        await db.execute(
            text(
                "SELECT (d.held_at IS NOT NULL OR EXISTS (SELECT 1 FROM tenant_settings s"
                " WHERE s.tenant_id = d.tenant_id AND s.held_at IS NOT NULL))"
                " AND EXISTS (SELECT 1 FROM chunks c WHERE c.document_id = d.id"
                " AND (c.version_id = d.current_version_id OR (d.current_version_id IS NULL"
                " AND EXISTS (SELECT 1 FROM audit_events a WHERE a.tenant_id = d.tenant_id"
                " AND a.action = 'document.malware_rejected'"
                " AND a.resource_id = CAST(d.id AS text)))))"
                " FROM documents d WHERE d.id = :d AND d.tenant_id = app_tenant()"
                " FOR NO KEY UPDATE OF d"
            ),
            {"d": document_id},
        )
    ).first()
    return found is not None and bool(found[0])
