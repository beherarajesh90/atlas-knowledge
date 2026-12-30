"""Keeps a workspace's documents in step with a configured source (ADR 0034).

What a source lists is added, updated and removed, and who may read each document is made to
match it. People are matched by verified address, nobody else is added, and there is no way to
say "everyone".

Access is taken away before anything else is done, because that can't be allowed to wait behind
an import or be undone by one that fails. It is given only when the file Atlas is serving is the
one the source has now: a change that opens a file to more people is often the change that took
something out of it.
"""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas import deletion, holds
from atlas.api.v1.ingest import add_version, requeue_newest
from atlas.audit import audit_in
from atlas.auth.deps import RequestContext
from atlas.config import ConnectorConfig, Settings
from atlas.connectors import folder, slack
from atlas.connectors.base import Item, ItemProblem, Listing, SourceUnavailable
from atlas.db.session import request_session
from atlas.errors import ProblemError
from atlas.ingestion.outbox import notify_index
from atlas.ingestion.parsers import ParseError, detect_mime, safe_filename
from atlas.ingestion.runtime import Runtime

log = structlog.get_logger()

# More than this share of the items gone at once looks like a fault, so an admin is asked.
PAUSE_SHARE = 0.2
DELETED_HERE = "Deleted in Atlas. It stays out while it's at the source."
SOME_FAILED = "Some items failed. They are tried again next time."

_NEWEST = (
    "(SELECT v.id FROM document_versions v WHERE v.document_id = d.id"
    " AND v.tenant_id = d.tenant_id ORDER BY v.version_number DESC LIMIT 1)"
)


@dataclass
class _Known:
    document_id: uuid.UUID | None
    marker: str
    retry: bool
    deleted: bool
    problem: str | None


@dataclass
class _Run:
    engine: AsyncEngine
    rt: Runtime
    tenant_id: uuid.UUID
    actor_id: uuid.UUID  # the admin synced documents are filed under
    source_id: uuid.UUID
    name: str
    added: int = 0
    updated: int = 0
    removed: int = 0
    # Chat: what is deleted or reworded at the source mustn't stay stored here.
    erases: bool = False

    def session(self) -> AbstractAsyncContextManager[AsyncSession]:
        return request_session(self.engine, user_id=self.actor_id, tenant_id=self.tenant_id)


def removals_digest(external_ids: list[str]) -> str:
    """Names exactly which items an admin is asked about, so a confirmation covers no others."""
    return hashlib.sha256("\0".join(sorted(external_ids)).encode()).hexdigest()


def _list(config: ConnectorConfig, settings: Settings) -> Listing:
    if config.kind == "folder":
        return folder.listing(Path(config.path), settings.max_upload_bytes)
    if config.kind == "slack_export":
        return slack.export_listing(Path(config.path), settings.max_upload_bytes)
    token = settings.slack_token.get_secret_value() if settings.slack_token else ""
    return slack.live_listing(token, settings.max_upload_bytes)


async def run_due(engine: AsyncEngine, rt: Runtime, settings: Settings) -> int:
    """Sync every configured source that is due. Returns how many ran."""
    # Closing comes first: it mustn't wait behind another source's import.
    await _switch_off_unconfigured(engine, rt, settings)
    ran = 0
    for config in settings.connectors:
        try:
            ran += await _run_one(engine, rt, settings, config)
        except Exception:
            log.warning("connector_failed", source=config.name, exc_info=True)
    return ran


async def _run_one(
    engine: AsyncEngine, rt: Runtime, settings: Settings, config: ConnectorConfig
) -> int:
    async with _locked(engine, f"atlas-connector:{config.workspace}:{config.name}") as mine:
        if not mine:
            return 0  # another process is syncing it
        return await _sync_if_due(engine, rt, settings, config)


@asynccontextmanager
async def _locked(engine: AsyncEngine, name: str) -> AsyncIterator[bool]:
    """A lock held for the length of the block, on a connection of its own. It is released by
    name: a pooled connection that is only returned would keep it."""
    async with engine.connect() as conn:
        holder = await conn.execution_options(isolation_level="AUTOCOMMIT")
        key = {"n": name}
        got = await holder.execute(text("SELECT pg_try_advisory_lock(hashtext(:n))"), key)
        mine = bool(got.scalar_one())
        try:
            yield mine
        finally:
            if mine:
                await holder.execute(text("SELECT pg_advisory_unlock(hashtext(:n))"), key)


async def _sync_if_due(
    engine: AsyncEngine, rt: Runtime, settings: Settings, config: ConnectorConfig
) -> int:
    async with request_session(engine, tenant_id=config.workspace) as db:
        actor = (
            await db.execute(
                text(
                    "SELECT user_id FROM tenant_memberships WHERE tenant_id = app_tenant()"
                    " AND role = 'admin' AND status = 'active' ORDER BY created_at LIMIT 1"
                )
            )
        ).scalar_one_or_none()
        if actor is None:
            log.warning("connector_workspace_unknown", source=config.name)
            return 0
        await db.execute(
            text(
                "INSERT INTO connector_sources (tenant_id, name, kind)"
                " VALUES (app_tenant(), :n, :k) ON CONFLICT (tenant_id, name) DO NOTHING"
            ),
            {"n": config.name, "k": config.kind},
        )
        # Whether it is due is asked by the database's clock, which wrote the last run.
        source_id, asked, confirmed, due = (
            await db.execute(
                text(
                    "SELECT id, run_requested, confirmed_digest, run_requested OR status = 'off'"
                    " OR last_run_at IS NULL"
                    " OR last_run_at <= now() - make_interval(secs => :s)"
                    " FROM connector_sources WHERE tenant_id = app_tenant() AND name = :n"
                    " FOR UPDATE"
                ),
                {"n": config.name, "s": settings.connector_interval_seconds},
            )
        ).one()
        if not due:
            return 0
        # Taken now, so that a button pressed while this run is under way is kept for the next.
        # A source coming back stops being "off" before it gives anyone access, so that taking
        # it out of the configuration again closes it even if this run never finishes.
        await db.execute(
            text(
                "UPDATE connector_sources SET run_requested = false, confirmed_digest = NULL,"
                " status = CASE WHEN status = 'off' THEN 'new' ELSE status END"
                " WHERE id = :i AND tenant_id = app_tenant()"
            ),
            {"i": source_id},
        )
    run = _Run(engine, rt, config.workspace, actor, source_id, config.name)
    run.erases = config.kind != "folder"
    await _sync(run, settings, config, asked, confirmed)
    return 1


async def _finish(
    run: _Run,
    status: str,
    message: str,
    pending: int = 0,
    digest: str | None = None,
    again: bool = False,  # due again at once
) -> None:
    async with run.session() as db:
        await db.execute(
            text(
                "UPDATE connector_sources SET status = :s, message = NULLIF(:m, ''),"
                " pending_removals = :p, pending_digest = :d,"
                " last_run_at = CASE WHEN :again THEN NULL ELSE now() END"
                " WHERE id = :i AND tenant_id = app_tenant()"
            ),
            {
                "s": status,
                "m": message[:1000],
                "p": pending,
                "d": digest,
                "again": again,
                "i": run.source_id,
            },
        )
        if run.added or run.updated or run.removed:
            await audit_in(
                db,
                tenant_id=run.tenant_id,
                actor_id=None,
                action="connector.sync",
                resource_type="connector",
                resource_id=str(run.source_id),
                correlation_id=None,
                detail={"added": run.added, "updated": run.updated, "removed": run.removed},
            )


async def _known(run: _Run) -> dict[str, _Known]:
    async with run.session() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT i.external_id, i.document_id, i.marker, i.retry,"
                    " COALESCE(d.status = 'deleted', false), i.problem FROM connector_items i"
                    " LEFT JOIN documents d ON d.id = i.document_id AND d.tenant_id = i.tenant_id"
                    " WHERE i.source_id = :s AND i.tenant_id = app_tenant()"
                ),
                {"s": run.source_id},
            )
        ).all()
    return {r[0]: _Known(r[1], r[2], r[3], r[4], r[5]) for r in rows}


async def _sync(
    run: _Run,
    settings: Settings,
    config: ConnectorConfig,
    asked: bool,
    confirmed: str | None,
) -> None:
    try:
        listing = await asyncio.to_thread(_list, config, settings)
    except SourceUnavailable as exc:
        # Nothing is known about the source, so nothing is changed.
        await _finish(run, "error", str(exc))
        return
    except Exception as exc:
        # Something no reader expected. Its message can quote the source, so only its kind is kept.
        log.warning("connector_list_failed", source=run.name, error=type(exc).__name__)
        await _finish(run, "error", "The source holds something that can't be read.")
        return
    if len({item.external_id for item in listing.items}) != len(listing.items):
        # One of the two would become a document nobody keeps in step.
        await _finish(run, "error", "The source lists the same item twice.")
        return

    known = await _known(run)
    present = {item.external_id: item for item in listing.items}
    notes = list(listing.notes)

    # First take away. Gone from the source means nobody reads it, deleted yet or not.
    for key, value in known.items():
        if value.document_id is None or value.deleted:
            continue
        item = present.get(key)
        try:
            await _narrow(run, value.document_id, item.readers if item else frozenset())
        except Exception:
            log.warning("connector_item_failed", source=run.name, exc_info=True)
            notes.append(SOME_FAILED)

    changed_meanwhile = False
    if listing.doubt is None:
        # Then bring in what changed, and last give access where the served file is current.
        for item in listing.items:
            if not await asyncio.to_thread(listing.unchanged):
                changed_meanwhile = True  # start again, so a removal doesn't wait for the rest
                break
            try:
                await _apply(run, item, known.get(item.external_id), asked)
            except Exception:
                log.warning("connector_item_failed", source=run.name, exc_info=True)
                notes.append(SOME_FAILED)
        if asked:
            await _retry_failed(run)
        for item in listing.items:
            if not await asyncio.to_thread(listing.unchanged):
                break  # who may read what has changed: the next run works from that
            try:
                await _widen(run, item)
            except Exception:
                log.warning("connector_item_failed", source=run.name, exc_info=True)
                notes.append(SOME_FAILED)
    else:
        notes.append(listing.doubt)

    status = "ok" if listing.doubt is None else "error"
    gone = {key: value for key, value in known.items() if key not in present}
    digest = removals_digest(list(gone))
    if len(gone) > PAUSE_SHARE * len(known) and confirmed != digest:
        notes.append(
            f"{len(gone)} of {len(known)} items are gone from the source. Nobody can read them"
            " now. Confirm to delete them."
        )
        message = " ".join(dict.fromkeys(notes))
        await _finish(run, "paused", message, len(gone), digest, again=changed_meanwhile)
        return

    held = 0
    for key, value in gone.items():
        try:
            await _remove(run, key, value)
        except ProblemError as exc:
            if exc.code == "on_hold":
                held += 1
            elif exc.code != "not_found":  # deleted by someone else just now: next run
                raise
    if held:
        notes.append(f"{held} removals are stopped by a legal hold.")
    await _finish(run, status, " ".join(dict.fromkeys(notes)), again=changed_meanwhile)


async def _purge_deleted(db: AsyncSession, run: _Run, document_id: uuid.UUID) -> None:
    """For a document that was deleted in Atlas: don't keep its file until retention ends."""
    await holds.require_free(db, document_id, deleted_too=True)
    asked = await db.execute(
        text(
            "UPDATE documents SET purge_requested_at = now() WHERE id = :i"
            " AND tenant_id = app_tenant() AND status = 'deleted' AND purged_at IS NULL"
            " AND purge_requested_at IS NULL RETURNING id"
        ),
        {"i": document_id},
    )
    if asked.first():
        await audit_in(
            db,
            tenant_id=run.tenant_id,
            actor_id=None,
            action="document.purge_request",
            resource_type="document",
            resource_id=str(document_id),
            correlation_id=None,
            detail={"source": run.name},
        )


async def _remove(run: _Run, external_id: str, value: _Known) -> None:
    async with run.session() as db:
        if value.document_id is not None and value.deleted and run.erases:
            await _purge_deleted(db, run, value.document_id)
        if value.document_id is not None and not value.deleted:
            await deletion.soft_delete(
                db,
                tenant_id=run.tenant_id,
                actor_id=None,
                document_id=value.document_id,
                purge=run.erases,
            )
            run.removed += 1
        await db.execute(
            text(
                "DELETE FROM connector_items WHERE source_id = :s AND external_id = :e"
                " AND tenant_id = app_tenant()"
            ),
            {"s": run.source_id, "e": external_id},
        )


async def _record(
    db: AsyncSession,
    run: _Run,
    item: Item,
    document_id: uuid.UUID | None,
    problem: str | None = None,
    retry: bool = False,
) -> None:
    await db.execute(
        text(
            "INSERT INTO connector_items (tenant_id, source_id, external_id, document_id,"
            " marker, problem, retry) VALUES (app_tenant(), :s, :e, :d, :m, :p, :r)"
            " ON CONFLICT (source_id, external_id) DO UPDATE SET document_id = :d,"
            " marker = :m, problem = :p, retry = :r"
        ),
        {
            "s": run.source_id,
            "e": item.external_id,
            "d": document_id,
            "m": item.marker,
            "p": problem,
            "r": retry,
        },
    )


async def _apply(run: _Run, item: Item, known: _Known | None, asked: bool) -> None:
    """Bring the item's content in if it has changed. Says nothing about who may read a document
    that already exists."""
    document_id = known.document_id if known else None
    if known and known.deleted:
        async with run.session() as db:
            # `retry` too: a hold may have stopped taking something back.
            changed = known.retry or known.marker != item.marker
            if run.erases and document_id is not None and changed:
                await _purge_deleted(db, run, document_id)
            await _record(db, run, item, document_id, DELETED_HERE)
        return
    # "Check now" also tries what was refused: a limit may have been raised since.
    if known and not known.retry and known.marker == item.marker:
        if not (asked and known.problem):
            return
    try:
        if run.erases and document_id is not None:
            document_id = await _erase_first(run, item, document_id)
        await _import(run, item, document_id)
        return
    except ItemProblem as exc:
        problem, retry = str(exc), exc.retry
    except ParseError as exc:
        problem, retry = exc.message, False
    except ProblemError as exc:
        # A full workspace or a legal hold: try again later.
        problem, retry = exc.detail, True
    async with run.session() as db:
        await _record(db, run, item, document_id, problem, retry)


async def _import(run: _Run, item: Item, document_id: uuid.UUID | None) -> None:
    data = await asyncio.to_thread(item.load)
    name = safe_filename(item.filename)
    mime = detect_mime(name, data)
    ctx = RequestContext(run.actor_id, run.tenant_id, "admin", None)
    async with run.session() as db:
        if document_id is not None:
            digest = hashlib.sha256(data).hexdigest()
            current = (
                await db.execute(
                    text(
                        "SELECT v.content_hash FROM document_versions v"
                        " WHERE v.document_id = :d AND v.tenant_id = app_tenant()"
                        " ORDER BY v.version_number DESC LIMIT 1"
                    ),
                    {"d": document_id},
                )
            ).scalar_one_or_none()
            if current == digest:  # only its time of change moved
                await _record(db, run, item, document_id)
                return
            older = (
                await db.execute(
                    text(
                        "SELECT 1 FROM document_versions WHERE document_id = :d"
                        " AND content_hash = :h AND tenant_id = app_tenant()"
                    ),
                    {"d": document_id, "h": digest},
                )
            ).first()
            if older is not None:
                # Back to content it had before, which can't be a second version of the same
                # document. It starts again as a new one.
                await deletion.soft_delete(
                    db,
                    tenant_id=run.tenant_id,
                    actor_id=None,
                    document_id=document_id,
                    purge=run.erases,
                )
                document_id = None
        new = document_id is None
        if new:
            document_id = await _create(db, run, item.title)
            assert document_id is not None
            # There is no earlier file to protect, and the text is indexed with its readers.
            await _set_readers(db, run, document_id, await _members(db, item.readers))
        else:
            # In the transaction that adds the file, so that it can't arrive for anyone it no
            # longer lists, whatever failed earlier in the run.
            assert document_id is not None
            await _narrow_in(db, run, document_id, item.readers)
        assert document_id is not None
        out = await add_version(db, run.rt, ctx, document_id, name, mime, data)
        await _record(db, run, item, document_id)
    run.added += new
    run.updated += not new
    await asyncio.to_thread(run.rt.dispatch, run.tenant_id, out.job_id)


async def _erase_first(run: _Run, item: Item, document_id: uuid.UUID) -> uuid.UUID | None:
    """When the source has taken something back, purge the document before the new file is tried,
    in a transaction of its own: a full workspace or a refused file mustn't keep the old text.
    A new version wouldn't do, since it keeps the earlier file. Returns the document still to add
    to, or None."""
    try:
        data: bytes | None = await asyncio.to_thread(item.load)
        detect_mime(safe_filename(item.filename), data or b"")
    except (ItemProblem, ParseError):
        data = None  # what it says now can't be compared, so the old file goes
    async with run.session() as db:
        key = (
            await db.execute(
                text(
                    "SELECT storage_key FROM document_versions WHERE document_id = :d"
                    " AND tenant_id = app_tenant() ORDER BY version_number DESC LIMIT 1"
                ),
                {"d": document_id},
            )
        ).scalar_one_or_none()
        if key is None:
            return document_id
        if data is not None and not slack.lost_text(await run.rt.store.get(key), data):
            return document_id
        await deletion.soft_delete(
            db,
            tenant_id=run.tenant_id,
            actor_id=None,
            document_id=document_id,
            purge=True,
        )
        await _record(db, run, item, None, retry=True)
    run.removed += 1
    return None


async def _create(db: AsyncSession, run: _Run, title: str) -> uuid.UUID:
    document_id: uuid.UUID = (
        await db.execute(
            text(
                "INSERT INTO documents (tenant_id, title, owner_id, source_type)"
                " VALUES (app_tenant(), :t, app_user(), 'connector') RETURNING id"
            ),
            {"t": title[:300] or "Untitled"},
        )
    ).scalar_one()
    await audit_in(
        db,
        tenant_id=run.tenant_id,
        actor_id=None,
        action="document.create",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=None,
        detail={"source": run.name},
    )
    return document_id


async def _retry_failed(run: _Run) -> None:
    """Someone pressed "Check now": process again the files whose processing failed. Nobody can
    do that from the document, because nobody manages a synced one."""
    async with run.session() as db:
        failed = await db.execute(
            text(
                "SELECT d.id FROM connector_items i JOIN documents d ON d.id = i.document_id"
                " AND d.tenant_id = i.tenant_id AND d.status = 'active'"
                " JOIN document_versions n ON n.status = 'failed' AND n.id = (SELECT v.id"
                " FROM document_versions v WHERE v.document_id = d.id"
                " AND v.tenant_id = d.tenant_id ORDER BY v.version_number DESC LIMIT 1)"
                " WHERE i.source_id = :s AND i.tenant_id = app_tenant()"
            ),
            {"s": run.source_id},
        )
        document_ids = list(failed.scalars())
    for document_id in document_ids:
        try:
            async with run.session() as db:
                job = await requeue_newest(db, document_id)
        except ProblemError:
            continue  # a legal hold
        if job is not None:
            await asyncio.to_thread(run.rt.dispatch, run.tenant_id, job)


async def _members(db: AsyncSession, addresses: frozenset[str]) -> set[uuid.UUID]:
    """The members whose verified address is listed. An address that two members have names
    neither of them."""
    found = await db.execute(
        text(
            "SELECT (array_agg(u.id))[1] FROM tenant_memberships m"
            " JOIN users u ON u.id = m.user_id"
            " WHERE m.tenant_id = app_tenant() AND m.status = 'active'"
            " AND m.role <> 'auditor' AND u.kind = 'person' AND u.status = 'active'"
            " AND lower(u.verified_email) = ANY(:a)"
            " GROUP BY lower(u.verified_email) HAVING count(*) = 1"
        ),
        {"a": sorted(addresses)},
    )
    return set(found.scalars())


async def _readers_of(db: AsyncSession, document_id: uuid.UUID) -> set[uuid.UUID]:
    found = await db.execute(
        text(
            "SELECT principal_id FROM document_acl WHERE document_id = :d"
            " AND tenant_id = app_tenant() AND principal_type = 'user' AND permission = 'read'"
        ),
        {"d": document_id},
    )
    return set(found.scalars())


async def _lock_document(db: AsyncSession, document_id: uuid.UUID) -> bool | None:
    """Lock the row and say whether what is served is the newest file, or None if the document
    is gone. With nothing served yet, only a document with one file counts: an older one could
    still be published."""
    await holds.share(db)  # before the row, in the order holds.py asks for
    row = (
        await db.execute(
            text(
                "SELECT d.current_version_id = " + _NEWEST + " OR (d.current_version_id IS NULL"  # noqa: S608
                " AND NOT EXISTS (SELECT 1 FROM document_versions o WHERE o.document_id = d.id"
                " AND o.tenant_id = d.tenant_id AND o.id <> " + _NEWEST + "))"
                " FROM documents d WHERE d.id = :d AND d.tenant_id = app_tenant()"
                " AND d.status = 'active' FOR NO KEY UPDATE OF d"
            ),
            {"d": document_id},
        )
    ).first()
    return None if row is None else bool(row[0])


async def _narrow_in(
    db: AsyncSession, run: _Run, document_id: uuid.UUID, addresses: frozenset[str]
) -> None:
    """Take access from everyone who isn't listed. Adds nobody."""
    if await _lock_document(db, document_id) is None:
        return
    allowed = await _members(db, addresses)
    await _set_readers(db, run, document_id, await _readers_of(db, document_id) & allowed)


async def _narrow(run: _Run, document_id: uuid.UUID, addresses: frozenset[str]) -> None:
    async with run.session() as db:
        await _narrow_in(db, run, document_id, addresses)


async def _widen(run: _Run, item: Item) -> None:
    """Give access to everyone listed, if the file being served is the one listed."""
    async with run.session() as db:
        document_id = (
            await db.execute(
                text(
                    "SELECT document_id FROM connector_items WHERE source_id = :s"
                    " AND external_id = :e AND tenant_id = app_tenant() AND marker = :m"
                    " AND problem IS NULL AND NOT retry"
                ),
                {"s": run.source_id, "e": item.external_id, "m": item.marker},
            )
        ).scalar_one_or_none()
        if document_id is None or not await _lock_document(db, document_id):
            return
        wanted = await _members(db, item.readers)
        if wanted - await _readers_of(db, document_id):
            await _drop_older_copies(db, run, document_id)
        await _set_readers(db, run, document_id, wanted)


async def _drop_older_copies(db: AsyncSession, run: _Run, document_id: uuid.UUID) -> None:
    """Certified answers, reports and test cases saved while an earlier file was served can hold
    what that file said. Someone new to the document mustn't read it from them."""
    answers = await db.execute(
        text(
            "DELETE FROM certified_answers WHERE tenant_id = app_tenant() AND id IN"
            " (SELECT s.certified_id FROM certified_sources s JOIN documents d"
            " ON d.id = s.document_id AND d.tenant_id = s.tenant_id"
            " WHERE d.id = :d AND s.version_id IS DISTINCT FROM d.current_version_id)"
            " RETURNING id"
        ),
        {"d": document_id},
    )
    for gone in answers.scalars().all():
        await audit_in(
            db,
            tenant_id=run.tenant_id,
            actor_id=None,
            action="certified.delete",
            resource_type="certified_answer",
            resource_id=str(gone),
            correlation_id=None,
        )
    await db.execute(
        text(
            "DELETE FROM feedback_reports WHERE tenant_id = app_tenant() AND id IN"
            " (SELECT r.report_id FROM report_sources r WHERE r.document_id = :d"
            " AND NOT EXISTS (SELECT 1 FROM chunks c JOIN documents d"
            " ON d.current_version_id = c.version_id WHERE c.id = r.chunk_id"
            " AND d.id = r.document_id))"
        ),
        {"d": document_id},
    )
    await db.execute(
        text(
            "DELETE FROM eval_cases e WHERE e.tenant_id = app_tenant() AND e.id IN"
            " (SELECT case_id FROM eval_case_documents WHERE document_id = :d)"
            " AND e.created_at < (SELECT COALESCE(j.finished_at, v.created_at)"
            " FROM documents d JOIN document_versions v ON v.id = d.current_version_id"
            " LEFT JOIN ingestion_jobs j ON j.version_id = v.id WHERE d.id = :d)"
        ),
        {"d": document_id},
    )


async def _set_readers(
    db: AsyncSession, run: _Run, document_id: uuid.UUID, wanted: set[uuid.UUID]
) -> None:
    current = {
        tuple(r)
        for r in await db.execute(
            text(
                "SELECT principal_type, principal_id, permission FROM document_acl"
                " WHERE document_id = :d AND tenant_id = app_tenant()"
            ),
            {"d": document_id},
        )
    }
    if current == {("user", user_id, "read") for user_id in wanted}:
        return
    await db.execute(
        text("DELETE FROM document_acl WHERE document_id = :d AND tenant_id = app_tenant()"),
        {"d": document_id},
    )
    for user_id in wanted:
        await db.execute(
            text(
                "INSERT INTO document_acl (tenant_id, document_id, principal_type, principal_id,"
                " permission, granted_by) VALUES (app_tenant(), :d, 'user', :u, 'read', :by)"
            ),
            {"d": document_id, "u": user_id, "by": run.actor_id},
        )
    await notify_index(db, [document_id], "refresh_acl")
    await audit_in(
        db,
        tenant_id=run.tenant_id,
        actor_id=None,
        action="connector.permissions",
        resource_type="document",
        resource_id=str(document_id),
        correlation_id=None,
        detail={"readers": len(wanted)},
    )


async def _switch_off_unconfigured(engine: AsyncEngine, rt: Runtime, settings: Settings) -> None:
    """A source taken out of the configuration can't be kept in step, so nobody reads its
    documents until it comes back."""
    configured = {(c.workspace, c.name) for c in settings.connectors}
    async with request_session(engine) as db:
        sources = (await db.execute(text("SELECT * FROM atlas_connector_sources()"))).all()
    for tenant_id, source_id, name, actor in sources:
        if (tenant_id, name) in configured or actor is None:
            continue
        try:
            async with _locked(engine, f"atlas-connector:{tenant_id}:{name}") as mine:
                if mine:  # else a process with the older configuration is syncing it
                    await _switch_off(_Run(engine, rt, tenant_id, actor, source_id, name))
        except Exception:
            log.warning("connector_failed", source=name, exc_info=True)


async def _switch_off(run: _Run) -> None:
    closed = True
    for value in (await _known(run)).values():
        if value.document_id is not None and not value.deleted:
            try:  # one that fails mustn't leave the others readable
                await _narrow(run, value.document_id, frozenset())
            except Exception:
                log.warning("connector_item_failed", source=run.name, exc_info=True)
                closed = False
    if closed:  # otherwise it is tried again
        await _finish(run, "off", "Not in the server's configuration. Nobody can read its files.")
