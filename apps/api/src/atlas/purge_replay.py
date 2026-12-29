"""After restoring a backup, delete and purge again what had been purged since it was taken.

Run:  python -m atlas.purge_replay [ledger file]

The ledger is written by the maintenance service and kept on its own volume, outside backups.
Every document in it is purged again, whatever the database says, because restoring only the file
store brings files back under a database that already counts them as purged. The maintenance
service does the purging; this only marks the documents for it.
"""

import asyncio
import json
import sys
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from atlas import holds
from atlas.config import get_settings
from atlas.db.session import request_session


def entries(lines: list[str]) -> tuple[list[tuple[uuid.UUID, uuid.UUID]], int]:
    """The documents the ledger names, once each, and how many lines could not be read."""
    wanted: set[tuple[uuid.UUID, uuid.UUID]] = set()
    bad = 0
    for line in filter(str.strip, lines):
        try:
            e = json.loads(line)
            wanted.add((uuid.UUID(e["tenant_id"]), uuid.UUID(e["document_id"])))
        except (ValueError, KeyError, TypeError, AttributeError):
            bad += 1
    return sorted(wanted), bad


async def replay(engine: AsyncEngine, lines: list[str]) -> tuple[int, list[str]]:
    """How many documents were marked, and the ids of held ones, which are left as they are."""
    marked, held = 0, []
    for tenant_id, document_id in entries(lines)[0]:
        async with request_session(engine, tenant_id=tenant_id) as db:
            await holds.share(db)
            one = {"d": document_id}
            row = (
                await db.execute(
                    text(
                        "SELECT d.held_at IS NOT NULL OR EXISTS (SELECT 1 FROM tenant_settings s"
                        " WHERE s.tenant_id = d.tenant_id AND s.held_at IS NOT NULL)"
                        " FROM documents d WHERE d.id = :d AND d.tenant_id = app_tenant()"
                        " FOR UPDATE OF d"
                    ),
                    one,
                )
            ).first()
            if row is None:
                continue  # not in this backup
            if row[0]:
                held.append(str(document_id))
                continue
            await db.execute(
                text(
                    "UPDATE documents SET status = 'deleted',"
                    " deleted_at = coalesce(deleted_at, now()), purge_requested_at = now(),"
                    " purged_at = NULL WHERE id = :d AND tenant_id = app_tenant()"
                ),
                one,
            )
            await db.execute(
                text(
                    "DELETE FROM purge_records WHERE document_id = :d AND tenant_id = app_tenant()"
                ),
                one,
            )
            marked += 1
    return marked, held


async def main(path: str) -> None:
    try:
        lines = (await asyncio.to_thread(Path(path).read_text, "utf-8", "replace")).splitlines()
    except FileNotFoundError:
        raise SystemExit(
            f"There is no ledger at {path}. That is expected only if nothing was ever purged."
        ) from None
    engine = create_async_engine(
        get_settings().database_url, poolclass=NullPool, hide_parameters=True
    )
    try:
        marked, held = await replay(engine, lines)
    finally:
        await engine.dispose()
    print(f"{marked} documents marked to be purged again")
    for document in held:
        print(f"{document} is on hold and was left alone; lift the hold and run this again")
    if bad := entries(lines)[1]:
        print(f"{bad} lines of the ledger could not be read and were skipped")


if __name__ == "__main__":
    ledger = sys.argv[1] if len(sys.argv) > 1 else get_settings().purge_ledger
    if not ledger:
        raise SystemExit("give the ledger file, or set ATLAS_PURGE_LEDGER")
    asyncio.run(main(ledger))
