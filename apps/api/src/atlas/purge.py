"""Removing what is left of a deleted document, and checking that it is gone.

Run by the maintenance service. A purge can be repeated: every step removes whatever is still
there, so one that stopped part way is finished by the next.
"""

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas import holds
from atlas.audit import audit_in
from atlas.db.session import request_session
from atlas.ingestion.runtime import Runtime
from atlas.rag import certified, reports

log = structlog.get_logger()

PURGED_TITLE = "Deleted document"
RETRY_MINUTES = 10

_STILL_HERE = (
    "chunks",
    "document_versions",
    "certified_sources",
    "report_sources",
    "eval_case_documents",
    "collection_documents",
    "document_acl",
)


def _prefix(tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"{tenant_id}/{document_id}/"


Outcome = Literal["waiting", "done", "stopped"]


async def _remove(
    engine: AsyncEngine, rt: Runtime, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> bool:
    """False when it can't be done yet: the document is held, or a worker is still on it."""
    async with request_session(engine, tenant_id=tenant_id) as db:
        one = {"d": document_id}
        await holds.share(db)  # a workspace hold placed now waits until this has finished
        found = (
            await db.execute(
                text(
                    "SELECT 1 FROM documents d WHERE d.id = :d AND d.tenant_id = app_tenant()"
                    " AND d.status = 'deleted' AND d.held_at IS NULL AND NOT EXISTS"
                    " (SELECT 1 FROM tenant_settings s WHERE s.tenant_id = d.tenant_id"
                    " AND s.held_at IS NOT NULL) FOR UPDATE OF d"
                ),
                one,
            )
        ).first()
        if found is None:
            return False
        await db.execute(
            text(
                "UPDATE ingestion_jobs SET status = 'failed', error_code = 'document_deleted',"
                " error_message = NULL, locked_until = NULL, finished_at = now(),"
                " updated_at = now() WHERE document_id = :d AND tenant_id = app_tenant()"
                " AND (status = 'queued' OR (status = 'running' AND locked_until < now()))"
            ),
            one,
        )
        running = (
            await db.execute(
                text(
                    "SELECT 1 FROM ingestion_jobs WHERE document_id = :d"
                    " AND tenant_id = app_tenant() AND status = 'running'"
                ),
                one,
            )
        ).first()
        if running is not None:
            return False  # next time round, once the worker has finished
        await rt.index.ensure()
        await rt.index.delete_document(tenant_id, document_id)
        for key in await rt.store.list(_prefix(tenant_id, document_id)):
            await rt.store.delete(key)
        await db.execute(text("SELECT atlas_purge_answers(app_tenant(), :d)"), one)
        await certified.forget_document(db, document_id)
        # Before the replacement link and this document's current file are cleared below.
        for retired in await certified.retire_outdated_by(db, document_id):
            await audit_in(
                db,
                tenant_id=tenant_id,
                actor_id=None,
                action="certified.withdraw",
                resource_type="certified_answer",
                resource_id=str(retired),
            )
        await reports.forget_document(db, document_id)
        for statement in (
            "DELETE FROM collection_documents WHERE document_id = :d",
            "DELETE FROM document_acl WHERE document_id = :d",
            "UPDATE documents SET replaced_by = NULL WHERE replaced_by = :d",
            "UPDATE documents SET title = '" + PURGED_TITLE + "', current_version_id = NULL,"
            " replaced_by = NULL, review_by = NULL, purge_requested_at = NULL,"
            " purged_at = coalesce(purged_at, now()) WHERE id = :d",
            # Passages and jobs go with their version.
            "DELETE FROM document_versions WHERE document_id = :d",
        ):
            await db.execute(text(f"{statement} AND tenant_id = app_tenant()"), one)
    return True


async def leftovers(
    engine: AsyncEngine, rt: Runtime, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> list[str]:
    """Where something of the document can still be found, by its id."""
    found = []
    if await rt.index.count_document(tenant_id, document_id):
        found.append("search index")
    if await rt.store.list(_prefix(tenant_id, document_id)):
        found.append("stored files")
    async with request_session(engine, tenant_id=tenant_id) as db:
        one = {"d": document_id}
        for table in _STILL_HERE:
            rows = await db.execute(
                text(
                    f"SELECT 1 FROM {table} WHERE document_id = :d"
                    " AND tenant_id = app_tenant() LIMIT 1"
                ),
                one,
            )
            if rows.first() is not None:
                found.append(table)
        used = await db.execute(text("SELECT atlas_answers_using(app_tenant(), :d)"), one)
        if used.scalar_one():
            found.append("saved answers")
    return found


async def _record(
    db: AsyncSession, tenant_id: uuid.UUID, document_id: uuid.UUID, problem: str | None
) -> None:
    await db.execute(
        text(
            "INSERT INTO purge_records (document_id, tenant_id, deleted_at, checked, problem,"
            " next_try_at) SELECT id, tenant_id, deleted_at, :ok, :p,"
            " CASE WHEN :ok THEN NULL ELSE now() + make_interval(mins => :wait) END"
            " FROM documents WHERE id = :d AND tenant_id = app_tenant()"
            " ON CONFLICT (document_id) DO UPDATE SET checked = excluded.checked,"
            " problem = excluded.problem, next_try_at = excluded.next_try_at, tried_at = now(),"
            " attempts = purge_records.attempts + 1"
        ),
        {"d": document_id, "ok": problem is None, "p": problem, "wait": RETRY_MINUTES},
    )
    await audit_in(
        db,
        tenant_id=tenant_id,
        actor_id=None,  # the maintenance service
        action="document.purge",
        resource_type="document",
        resource_id=str(document_id),
        outcome="success" if problem is None else "error",
        detail={"problem": problem} if problem else None,
    )


def _append(path: str, line: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        # A write that was cut short (a full disk) must not swallow the next line too.
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write(line.encode() + b"\n")
        f.flush()
        os.fsync(f.fileno())


async def purge_one(
    engine: AsyncEngine,
    rt: Runtime,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    ledger: str = "",
) -> Outcome:
    """Purge one deleted document and write what came of it. "stopped" means an error ended it."""
    outcome: Outcome = "done"
    try:
        if not await _remove(engine, rt, tenant_id, document_id):
            return "waiting"
        problems = []
        if ledger:
            line = json.dumps(
                {
                    "tenant_id": str(tenant_id),
                    "document_id": str(document_id),
                    "purged_at": datetime.now(UTC).isoformat(timespec="seconds"),
                }
            )
            try:
                await asyncio.to_thread(_append, ledger, line)
            except OSError:
                log.warning("purge_ledger_not_written", exc_info=True)
                problems.append("purge ledger")
        problems += await leftovers(engine, rt, tenant_id, document_id)
        problem = ", ".join(problems) or None
    except Exception as exc:
        log.warning("purge_failed", document_id=str(document_id), exc_info=True)
        problem = f"stopped by {type(exc).__name__}"
        outcome = "stopped"
    async with request_session(engine, tenant_id=tenant_id) as db:
        await _record(db, tenant_id, document_id, problem)
    return outcome


async def purge_due(engine: AsyncEngine, rt: Runtime, ledger: str = "", limit: int = 20) -> int:
    async with request_session(engine) as db:
        due = (await db.execute(text("SELECT * FROM atlas_due_purges(:n)"), {"n": limit})).all()
    done = 0
    for tenant_id, document_id in due:
        outcome = await purge_one(engine, rt, tenant_id, document_id, ledger)
        done += outcome != "waiting"
        if outcome == "stopped":
            break  # probably a store that is down: don't hold up the loop waiting on it again
    return done


async def apply_retention(engine: AsyncEngine) -> int:
    """Delete conversations nobody has used for longer than their workspace keeps them."""
    async with request_session(engine) as db:
        return int((await db.execute(text("SELECT atlas_apply_retention()"))).scalar_one())
