"""How much one workspace may store."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.errors import ProblemError

DEFAULT_DOCUMENTS = 10_000
DEFAULT_STORAGE_MB = 10_240

_USED = (
    "SELECT"
    " (SELECT count(*) FROM documents WHERE tenant_id = app_tenant() AND purged_at IS NULL),"
    " (SELECT coalesce(sum(size_bytes), 0) FROM document_versions WHERE tenant_id = app_tenant())"
)


async def used(db: AsyncSession) -> tuple[int, int]:
    """Documents and bytes of uploaded files, counting every version and whatever has been
    deleted but not yet purged."""
    documents, size = (await db.execute(text(_USED))).one()
    return int(documents), int(size)


async def require_room(db: AsyncSession, *, new_document: bool) -> None:
    """Call after the new rows are inserted: it counts them, and refusing rolls them back.
    Uploads to one workspace wait here for each other, so two can't both take the last place."""
    await db.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtextextended('atlas-upload:' || app_tenant()::text, 0))"
        )
    )
    documents, size = await used(db)
    row = (
        await db.execute(
            text(
                "SELECT max_documents, max_storage_mb FROM tenant_settings"
                " WHERE tenant_id = app_tenant()"
            )
        )
    ).first()
    max_documents, max_mb = row or (DEFAULT_DOCUMENTS, DEFAULT_STORAGE_MB)
    if new_document and documents > max_documents:
        raise ProblemError(
            409,
            "workspace_full",
            "Workspace is full",
            f"This workspace holds its limit of {max_documents} documents. Deleted documents"
            " count until they are purged. An admin can raise the limit.",
        )
    if size > max_mb * 1024 * 1024:
        raise ProblemError(
            409,
            "workspace_full",
            "Workspace is full",
            f"This file would take the workspace over its {max_mb} MB of stored files. Deleted"
            " documents count until they are purged. An admin can raise the limit.",
        )
