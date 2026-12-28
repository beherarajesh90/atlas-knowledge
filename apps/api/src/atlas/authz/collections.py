"""Who can see a collection. Aliases: col = collections, d = documents.

A collection is a label and grants nothing. Its name can still say something, so it is shown only
to someone who can read a document inside it, and to the people who curate collections.
"""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_curate_collections, can_read_content_by_role

# How many active documents in the collection the caller may read.
READABLE_COUNT = f"""(SELECT count(*) FROM collection_documents cd
  JOIN documents d ON d.id = cd.document_id AND d.tenant_id = cd.tenant_id
  WHERE cd.collection_id = col.id AND d.status = 'active' AND {acl_sql.CAN_READ})"""


async def visible(
    db: AsyncSession, role: str, ids: list[uuid.UUID] | None = None
) -> list[tuple[uuid.UUID, str, int]]:
    """(id, name, readable documents) of the collections the caller may see, by name. `ids`
    narrows the answer to those, and unknown or hidden ones are simply absent."""
    if not can_read_content_by_role(role):
        return []
    only = "" if ids is None else " AND col.id = ANY(:ids)"
    rows = (
        await db.execute(
            text(
                f"SELECT col.id, col.name, {READABLE_COUNT} FROM collections col"
                f" WHERE col.tenant_id = app_tenant(){only} ORDER BY lower(col.name), col.id"
            ),
            {} if ids is None else {"ids": ids},
        )
    ).all()
    curator = can_curate_collections(role)
    return [(r[0], r[1], r[2]) for r in rows if curator or r[2] > 0]
