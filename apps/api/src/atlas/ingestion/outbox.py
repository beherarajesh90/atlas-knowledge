"""Write index-change notices in the same transaction as the change that needs them."""

import uuid
from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def notify_index(db: AsyncSession, document_ids: Iterable[uuid.UUID], op: str) -> None:
    for doc_id in set(document_ids):
        await db.execute(
            text(
                "INSERT INTO index_outbox (tenant_id, document_id, op)"
                " VALUES (app_tenant(), :d, :o)"
            ),
            {"d": doc_id, "o": op},
        )


async def document_principals(db: AsyncSession, document_id: uuid.UUID) -> list[str]:
    """Everyone the index should treat as allowed to read this document right now."""
    owner = (
        await db.execute(
            text(
                "SELECT owner_id, source_type FROM documents"
                " WHERE id = :d AND tenant_id = app_tenant()"
            ),
            {"d": document_id},
        )
    ).one()
    grants = (
        await db.execute(
            text(
                "SELECT principal_type, principal_id FROM document_acl"
                " WHERE document_id = :d AND tenant_id = app_tenant()"
                " AND permission IN ('read', 'manage')"
            ),
            {"d": document_id},
        )
    ).all()
    owners = [] if owner[1] == "connector" else [f"user:{owner[0]}"]  # see authz.documents.owns
    return sorted({*owners, *(f"{t}:{i}" for t, i in grants)})
