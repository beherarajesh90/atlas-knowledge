"""Legal holds. While one is in place, nothing it covers is destroyed: a held document can't be
deleted, given a new version or purged, and a held workspace also keeps its conversations."""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.errors import ProblemError, not_found


def _held(what: str) -> ProblemError:
    return ProblemError(
        409, "on_hold", "On hold", f"A legal hold covers {what}. An admin has to lift it first."
    )


async def require_workspace_free(db: AsyncSession) -> None:
    held = (
        await db.execute(
            text(
                "SELECT 1 FROM tenant_settings WHERE tenant_id = app_tenant()"
                " AND held_at IS NOT NULL"
            )
        )
    ).first()
    if held is not None:
        raise _held("this workspace")


async def require_free(db: AsyncSession, document_id: uuid.UUID) -> None:
    """Call before destroying anything of a document. The row stays locked until the transaction
    ends, so a hold placed at the same moment waits, or is seen here."""
    found = (
        await db.execute(
            text(
                "SELECT held_at FROM documents WHERE id = :d AND tenant_id = app_tenant()"
                " FOR NO KEY UPDATE"
            ),
            {"d": document_id},
        )
    ).first()
    if found is None:
        raise not_found("document")
    if found[0] is not None:
        raise _held("this document")
    await require_workspace_free(db)
