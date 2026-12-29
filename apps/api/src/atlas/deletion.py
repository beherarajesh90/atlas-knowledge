"""Deleting a document: used by the API and by a connector when an item leaves its source."""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas import holds
from atlas.audit import audit_in
from atlas.ingestion.outbox import notify_index
from atlas.rag import certified, reports


async def soft_delete(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,  # None when the source removed it
    document_id: uuid.UUID,
    purge: bool = False,
    correlation_id: str | None = None,
) -> None:
    """The document stops being found at once. Refused while a legal hold covers it. The caller
    has already decided that the actor may do this."""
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
            tenant_id=tenant_id,
            actor_id=actor_id,
            action="certified.delete",
            resource_type="certified_answer",
            resource_id=str(gone),
            correlation_id=correlation_id,
        )
    await reports.forget_document(db, document_id)
    await audit_in(
        db,
        tenant_id=tenant_id,
        actor_id=actor_id,
        action="document.delete",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=correlation_id,
        detail={"purge": "at once"} if purge else None,
    )
