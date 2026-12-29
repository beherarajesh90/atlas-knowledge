"""After restoring a backup, delete and purge again what had been purged since it was taken.

Run:  python -m atlas.purge_replay [ledger file]

The ledger is written by the maintenance service and kept on its own volume, outside backups.
The maintenance service does the purging; this only marks the documents for it.
"""

import asyncio
import json
import sys
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from atlas.config import get_settings
from atlas.db.session import request_session


async def replay(engine: AsyncEngine, lines: list[str]) -> tuple[int, list[str]]:
    """How many documents were marked, and the ids of held ones, which are left alone."""
    wanted = {(e["tenant_id"], e["document_id"]) for e in map(json.loads, filter(None, lines))}
    marked, held = 0, []
    for tenant, document in sorted(wanted):
        tenant_id, document_id = uuid.UUID(tenant), uuid.UUID(document)
        async with request_session(engine, tenant_id=tenant_id) as db:
            row = (
                await db.execute(
                    text(
                        "UPDATE documents SET status = 'deleted',"
                        " deleted_at = coalesce(deleted_at, now()), purge_requested_at = now(),"
                        " purged_at = NULL WHERE id = :d AND tenant_id = app_tenant()"
                        " AND (status <> 'deleted' OR purged_at IS NULL)"
                        " RETURNING held_at IS NOT NULL"
                    ),
                    {"d": document_id},
                )
            ).first()
            if row is None:
                continue  # not in this backup, or already purged in it
            if row[0]:
                held.append(document)
                continue
            await db.execute(
                text(
                    "DELETE FROM purge_records WHERE document_id = :d AND tenant_id = app_tenant()"
                ),
                {"d": document_id},
            )
            marked += 1
    return marked, held


async def main(path: str) -> None:
    lines = (await asyncio.to_thread(Path(path).read_text, "utf-8")).splitlines()
    engine = create_async_engine(
        get_settings().database_url, poolclass=NullPool, hide_parameters=True
    )
    try:
        marked, held = await replay(engine, lines)
    finally:
        await engine.dispose()
    print(f"{marked} documents marked to be purged again")
    for document in held:
        print(f"{document} is on hold and was not purged; lift the hold and run this again")


if __name__ == "__main__":
    ledger = sys.argv[1] if len(sys.argv) > 1 else get_settings().purge_ledger
    if not ledger:
        raise SystemExit("give the ledger file, or set ATLAS_PURGE_LEDGER")
    asyncio.run(main(ledger))
