"""Ingestion pipeline and index maintenance.

process_job is safe to run twice, concurrently or after a crash: the claim is a conditional
UPDATE, chunk ids are deterministic, and promotion only moves a document forward. A failure that
retrying cannot fix (corrupt file, unsupported content) marks the job failed with a short code; any
other failure puts the job back in the queue until it runs out of attempts.
"""

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Literal

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas import holds, pii, scanning
from atlas.audit import audit_separately
from atlas.config import Settings, get_settings
from atlas.db.session import request_session
from atlas.ingestion.chunking import chunk_id, chunk_sections, embed_input, indexed_body, opening_of
from atlas.ingestion.describe import describe_pictures
from atlas.ingestion.index import IndexedChunk
from atlas.ingestion.outbox import document_principals, notify_index
from atlas.ingestion.parser_client import ParserUnavailable, parse_document, read_tables
from atlas.ingestion.parsers import PARSER_VERSION, ParseError
from atlas.ingestion.parsers.tables import TABLE_MIMES
from atlas.ingestion.runtime import Runtime
from atlas.ingestion.sealed import StorageKeyError
from atlas.ingestion.storage import rows_key
from atlas.observability.spans import span

log = structlog.get_logger()

# The viewer loads all of a file's saved rows into the API for each request.
MAX_SAVED_ROWS_BYTES = 8 * 1024 * 1024

Outcome = Literal["succeeded", "skipped", "failed", "retry", "waiting"]
LOCK_MINUTES = 5


async def _claim(engine: AsyncEngine, tenant_id: uuid.UUID, job_id: uuid.UUID):  # type: ignore[no-untyped-def]
    async with request_session(engine, tenant_id=tenant_id) as db:
        return (
            await db.execute(
                text(
                    "UPDATE ingestion_jobs SET status = 'running',"
                    " attempt_count = attempt_count + 1,"
                    " locked_until = now() + make_interval(mins => :lock), updated_at = now(),"
                    " error_code = NULL, error_message = NULL"
                    " WHERE id = :j AND tenant_id = app_tenant() AND attempt_count < max_attempts"
                    " AND (status = 'queued' OR (status = 'running' AND locked_until < now()))"
                    " RETURNING version_id, document_id, attempt_count, max_attempts"
                ),
                {"j": job_id, "lock": LOCK_MINUTES},
            )
        ).first()


async def _fail_exhausted(engine: AsyncEngine, tenant_id: uuid.UUID, job_id: uuid.UUID) -> bool:
    """A job whose workers keep dying (the file crashes the parser, or the machine runs out of
    memory) never reports its own failure. Once its last lease has expired with no attempts
    left, mark it failed so it stops being re-sent and shows up as failed."""
    async with request_session(engine, tenant_id=tenant_id) as db:
        row = (
            await db.execute(
                text(
                    "UPDATE ingestion_jobs SET status = 'failed', error_code = 'worker_crashed',"
                    " error_message = 'Processing kept stopping unexpectedly.',"
                    " locked_until = NULL, finished_at = now(), updated_at = now()"
                    " WHERE id = :j AND tenant_id = app_tenant() AND status = 'running'"
                    " AND locked_until < now() AND attempt_count >= max_attempts"
                    " RETURNING version_id"
                ),
                {"j": job_id},
            )
        ).first()
        if row is None:
            return False
        await db.execute(
            text(
                "UPDATE document_versions SET status = 'failed'"
                " WHERE id = :v AND tenant_id = app_tenant() AND status <> 'ready'"
            ),
            {"v": row[0]},
        )
        return True


async def _renew(
    engine: AsyncEngine, tenant_id: uuid.UUID, job_id: uuid.UUID, attempt: int
) -> None:
    """Extend the lease, and stop this worker if it has been replaced by a newer attempt."""
    async with request_session(engine, tenant_id=tenant_id) as db:
        n = (
            await db.execute(
                text(
                    "UPDATE ingestion_jobs SET locked_until = now() + make_interval(mins => :lock)"
                    " WHERE id = :j AND tenant_id = app_tenant() AND status = 'running'"
                    " AND attempt_count = :a RETURNING 1"
                ),
                {"j": job_id, "lock": LOCK_MINUTES, "a": attempt},
            )
        ).first()
    if n is None:
        raise LeaseLost


class LeaseLost(Exception):
    """Another worker has taken over this job."""


class Held(Exception):
    """A legal hold keeps the passages this job would replace. It waits."""


class StoreLocked(Exception):
    """The storage encryption key doesn't fit, so no file can be read."""


async def _stop_serving(
    engine: AsyncEngine,
    rt: Runtime,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> None:
    """A rejected file may have passed an earlier reading. Everything that serves a document asks
    for its current version, so it stops having one. Nothing is destroyed, so a hold is kept."""
    async with request_session(engine, tenant_id=tenant_id) as db:
        hidden = (
            await db.execute(
                text(
                    "UPDATE documents SET current_version_id = NULL WHERE id = :d"
                    " AND tenant_id = app_tenant() AND current_version_id = :v RETURNING 1"
                ),
                {"d": document_id, "v": version_id},
            )
        ).first()
    if hidden is None:
        return
    try:
        await rt.index.delete_document(tenant_id, document_id)
    except Exception:  # noqa: BLE001 - search asks Postgres again, which now says no
        log.warning("rejected_file_left_in_index", document_id=str(document_id), exc_info=True)


async def _not_held(db: AsyncSession, document_id: uuid.UUID) -> None:
    if await holds.blocks_replacing(db, document_id):
        raise Held


async def _finish_failed(
    engine: AsyncEngine,
    tenant_id: uuid.UUID,
    job_id: uuid.UUID,
    attempt: int,
    version_id: uuid.UUID,
    code: str,
    message: str,
) -> None:
    async with request_session(engine, tenant_id=tenant_id) as db:
        done = (
            await db.execute(
                text(
                    "UPDATE ingestion_jobs SET status = 'failed', error_code = :c,"
                    " error_message = :m, locked_until = NULL, finished_at = now(),"
                    " updated_at = now() WHERE id = :j AND tenant_id = app_tenant()"
                    " AND attempt_count = :a RETURNING 1"
                ),
                {"j": job_id, "c": code, "m": message[:300], "a": attempt},
            )
        ).first()
        if done is not None:
            await db.execute(
                text(
                    "UPDATE document_versions SET status = 'failed'"
                    " WHERE id = :v AND tenant_id = app_tenant()"
                ),
                {"v": version_id},
            )


HOLD_WAIT = "Waiting: a legal hold keeps the passages this would replace."
SCANNER_WAIT = "Waiting for the malware scanner."
KEY_WAIT = "Waiting: the server can't read stored files. An operator has to check its key."


async def _wait(
    engine: AsyncEngine,
    tenant_id: uuid.UUID,
    job_id: uuid.UUID,
    attempt: int,
    code: str,
    message: str,
) -> None:
    """Back to the queue with the attempt given back: it wasn't the file's fault. The maintenance
    service sends it again."""
    async with request_session(engine, tenant_id=tenant_id) as db:
        await db.execute(
            text(
                "UPDATE ingestion_jobs SET status = 'queued', locked_until = NULL,"
                " attempt_count = attempt_count - 1, error_code = :c, error_message = :m,"
                " updated_at = now() WHERE id = :j AND tenant_id = app_tenant()"
                " AND attempt_count = :a"
            ),
            {"j": job_id, "a": attempt, "c": code, "m": message},
        )


async def process_job(
    engine: AsyncEngine, rt: Runtime, tenant_id: uuid.UUID, job_id: uuid.UUID
) -> Outcome:
    claimed = await _claim(engine, tenant_id, job_id)
    if claimed is None:
        if await _fail_exhausted(engine, tenant_id, job_id):
            log.warning("ingestion_gave_up", job_id=str(job_id))
            return "failed"
        return "skipped"
    version_id, document_id, attempt, max_attempts = claimed
    try:
        await _run(engine, rt, tenant_id, job_id, attempt, document_id, version_id)
    except LeaseLost:
        return "skipped"
    except StoreLocked:
        # A key mistake is the server's, not the file's. It waits until the server is fixed.
        log.error("storage_key_wrong", job_id=str(job_id))
        await _wait(engine, tenant_id, job_id, attempt, "waiting_for_storage_key", KEY_WAIT)
        return "waiting"
    except Held:
        await _wait(engine, tenant_id, job_id, attempt, "waiting_for_hold", HOLD_WAIT)
        return "waiting"
    except scanning.ScannerUnavailable as exc:
        log.warning("scanner_unavailable", job_id=str(job_id), reason=str(exc))
        await _wait(engine, tenant_id, job_id, attempt, "waiting_for_scanner", SCANNER_WAIT)
        return "waiting"
    except scanning.Infected as exc:
        await _finish_failed(
            engine,
            tenant_id,
            job_id,
            attempt,
            version_id,
            "malware",
            "The malware scanner rejected this file.",
        )
        await _stop_serving(engine, rt, tenant_id, document_id, version_id)
        await audit_separately(
            engine,
            tenant_id=tenant_id,
            actor_id=None,
            action="document.malware_rejected",
            resource_type="document",
            resource_id=str(document_id),
            detail={"signature": exc.signature, "version_id": str(version_id)},
        )
        log.warning("malware_rejected", job_id=str(job_id))
        return "failed"
    except scanning.TooLargeToScan:
        await _finish_failed(
            engine,
            tenant_id,
            job_id,
            attempt,
            version_id,
            "too_large_to_scan",
            "The file is larger than the malware scanner accepts.",
        )
        return "failed"
    except ParseError as exc:
        await _finish_failed(engine, tenant_id, job_id, attempt, version_id, exc.code, exc.message)
        log.info("ingestion_failed", job_id=str(job_id), code=exc.code)
        return "failed"
    except Exception as exc:
        log.warning("ingestion_error", job_id=str(job_id), attempt=attempt, exc_info=True)
        if attempt >= max_attempts:
            await _finish_failed(
                engine,
                tenant_id,
                job_id,
                attempt,
                version_id,
                "processing_error",
                type(exc).__name__,
            )
            return "failed"
        async with request_session(engine, tenant_id=tenant_id) as db:
            await db.execute(
                text(
                    "UPDATE ingestion_jobs SET status = 'queued', locked_until = NULL,"
                    " error_code = 'retrying', error_message = :m, updated_at = now()"
                    " WHERE id = :j AND tenant_id = app_tenant() AND attempt_count = :a"
                ),
                {"j": job_id, "m": type(exc).__name__, "a": attempt},
            )
        return "retry"
    async with request_session(engine, tenant_id=tenant_id) as db:
        done = (
            await db.execute(
                text(
                    "UPDATE ingestion_jobs SET status = 'succeeded', locked_until = NULL,"
                    " finished_at = now(), updated_at = now()"
                    " WHERE id = :j AND tenant_id = app_tenant() AND attempt_count = :a"
                    " RETURNING 1"
                ),
                {"j": job_id, "a": attempt},
            )
        ).first()
    return "succeeded" if done is not None else "skipped"


EMBED_BATCH = 64
INDEX_BATCH = 200


async def _save_rows(
    rt: Runtime,
    settings: Settings,
    storage_key: str,
    mime: str,
    data: bytes,
    filename: str,
    *,
    progress: Callable[[], Awaitable[None]],
    deadline: float,
) -> None:
    """Keep a spreadsheet's rows for the source viewer. Without them it shows the passages as
    text, so failing to read or save them never fails the file. Rows from an earlier reading are
    removed then, because they may no longer match the passages."""
    if mime not in TABLE_MIMES:
        return
    saved = b""
    try:
        tables = await read_tables(
            settings, mime, data, filename, progress=progress, deadline=deadline
        )
        if tables:
            saved = json.dumps(tables, ensure_ascii=False).encode()
    except (ParseError, ParserUnavailable) as exc:
        log.warning("rows_not_saved", reason=str(exc)[:200])
    try:
        if saved and len(saved) <= MAX_SAVED_ROWS_BYTES:
            await rt.store.put(rows_key(storage_key), saved, "application/json")
        else:
            await rt.store.delete(rows_key(storage_key))
    except Exception as exc:  # the store raises many types, and the rows are optional
        log.warning("rows_not_saved", reason=type(exc).__name__)


async def _run(
    engine: AsyncEngine,
    rt: Runtime,
    tenant_id: uuid.UUID,
    job_id: uuid.UUID,
    attempt: int,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> None:
    await rt.index.ensure()
    async with request_session(engine, tenant_id=tenant_id) as db:
        v = (
            await db.execute(
                text(
                    "SELECT storage_key, mime_type, version_number, filename, sealed"
                    " FROM document_versions WHERE id = :v AND tenant_id = app_tenant()"
                ),
                {"v": version_id},
            )
        ).one()
        principals = await document_principals(db, document_id)
        await _not_held(db, document_id)  # before any work; checked again before each removal
    storage_key, mime, number, filename, sealed = v

    try:
        await rt.store.check()
    except StorageKeyError as exc:
        raise StoreLocked from exc
    data = await rt.store.get(storage_key, sealed=sealed)
    settings = rt.settings or get_settings()
    if settings.clamav_address:
        await _renew(engine, tenant_id, job_id, attempt)
        await scanning.scan(settings.clamav_address, data)
        await _renew(engine, tenant_id, job_id, attempt)
    deadline = time.monotonic() + settings.ingest_job_budget_seconds
    parsed = await parse_document(
        settings,
        mime,
        data,
        filename,
        progress=lambda: _renew(engine, tenant_id, job_id, attempt),
        deadline=deadline,
    )
    await _save_rows(
        rt,
        settings,
        storage_key,
        mime,
        data,
        filename,
        progress=lambda: _renew(engine, tenant_id, job_id, attempt),
        deadline=deadline,
    )
    hints = await asyncio.to_thread(pii.count, [s.text for s in parsed.sections])
    chunks = chunk_sections(parsed.sections)
    opening = opening_of(chunks[0].text, settings.index_opening_chars) if chunks else ""
    indexed_text = [indexed_body(c.text, c.ordinal, opening) for c in chunks]
    inputs = [embed_input(c.section, body) for c, body in zip(chunks, indexed_text, strict=True)]
    vectors: list[list[float]] = []
    for i in range(0, len(inputs), EMBED_BATCH):
        await _renew(engine, tenant_id, job_id, attempt)
        batch = inputs[i : i + EMBED_BATCH]
        with span("embed.documents", model=rt.embedder.model_id, texts=len(batch)):
            vectors += await rt.embedder.embed_documents(batch)

    await _renew(engine, tenant_id, job_id, attempt)
    async with request_session(engine, tenant_id=tenant_id) as db:
        await _not_held(db, document_id)
        await db.execute(
            text("DELETE FROM chunks WHERE version_id = :v AND tenant_id = app_tenant()"),
            {"v": version_id},
        )
        for c in chunks:
            await db.execute(
                text(
                    "INSERT INTO chunks (id, tenant_id, document_id, version_id, ordinal, text,"
                    " section, page, extraction, content_hash) VALUES (:id, app_tenant(), :d, :v,"
                    " :o, :t, :s, :p, :x, md5(:t))"
                ),
                {
                    "id": chunk_id(version_id, c.ordinal, c.text),
                    "d": document_id,
                    "v": version_id,
                    "o": c.ordinal,
                    "t": c.text,
                    "s": c.section,
                    "p": c.page,
                    "x": c.extraction,
                },
            )

    indexed = [
        IndexedChunk(
            chunk_id=chunk_id(version_id, c.ordinal, c.text),
            tenant_id=tenant_id,
            document_id=document_id,
            version_id=version_id,
            ordinal=c.ordinal,
            text=body,
            section=c.section,
            principals=principals,
            embedding=vec,
        )
        for c, body, vec in zip(chunks, indexed_text, vectors, strict=True)
    ]
    for i in range(0, len(indexed), INDEX_BATCH):
        await _renew(engine, tenant_id, job_id, attempt)
        await rt.index.upsert(indexed[i : i + INDEX_BATCH])

    await _renew(engine, tenant_id, job_id, attempt)
    async with request_session(engine, tenant_id=tenant_id) as db:
        # Asked before the current file changes below: it is what a hold keeps.
        await _not_held(db, document_id)
        await db.execute(
            text(
                "UPDATE document_versions SET status = 'ready', parser_version = :p,"
                " parse_notes = :n, description_model = NULL, pii_hints = CAST(:pii AS jsonb)"
                " WHERE id = :v AND tenant_id = app_tenant()"
            ),
            {
                "v": version_id,
                "p": PARSER_VERSION,
                "n": "\n".join(parsed.notes) or None,
                "pii": json.dumps(hints),
            },
        )
        # Only move forward: a slow older version must not replace a newer one.
        await db.execute(
            text(
                "UPDATE documents SET current_version_id = :v WHERE id = :d"
                " AND tenant_id = app_tenant() AND status <> 'deleted'"
                " AND (current_version_id IS NULL"
                " OR (SELECT version_number FROM document_versions"
                "     WHERE id = documents.current_version_id) < :n)"
            ),
            {"v": version_id, "d": document_id, "n": number},
        )
        current = (
            await db.execute(
                text(
                    "SELECT current_version_id FROM documents"
                    " WHERE id = :d AND tenant_id = app_tenant()"
                ),
                {"d": document_id},
            )
        ).scalar_one()
        await db.execute(
            text(
                "DELETE FROM chunks WHERE document_id = :d AND version_id <> :c"
                " AND tenant_id = app_tenant()"
            ),
            {"d": document_id, "c": current},
        )
        # The ACL may have changed while we worked, before these chunks existed in the index.
        await notify_index(db, [document_id], "refresh_acl")
    await rt.index.delete_unlisted(tenant_id, version_id, [i.chunk_id for i in indexed])
    await rt.index.delete_other_versions(tenant_id, document_id, current)

    # The file is searchable now. Descriptions of its pictures, if the workspace wants them, are a
    # second step that can fail without taking the file down with it.
    try:
        await describe_pictures(
            engine,
            rt,
            settings,
            tenant_id,
            document_id,
            version_id,
            mime,
            filename,
            data,
            lambda: _renew(engine, tenant_id, job_id, attempt),
            deadline,
        )
    except LeaseLost:
        raise
    except Exception:
        log.warning("description_step_failed", job_id=str(job_id), exc_info=True)


async def relay_outbox(engine: AsyncEngine, rt: Runtime, limit: int = 50) -> int:
    """Apply pending index changes. Returns how many were applied."""
    async with request_session(engine) as db:
        rows = (await db.execute(text("SELECT * FROM atlas_claim_outbox(:n)"), {"n": limit})).all()
    done = 0
    for outbox_id, tenant_id, document_id, op in rows:
        try:
            await rt.index.ensure()
            async with request_session(engine, tenant_id=tenant_id) as db:
                status = (
                    await db.execute(
                        text(
                            "SELECT status FROM documents"
                            " WHERE id = :d AND tenant_id = app_tenant()"
                        ),
                        {"d": document_id},
                    )
                ).scalar_one_or_none()
                if op == "delete_document" or status in (None, "deleted"):
                    await rt.index.delete_document(tenant_id, document_id)
                    # The passages are copies of the document's text, so they go with it.
                    await db.execute(
                        text(
                            "DELETE FROM chunks WHERE document_id = :d AND tenant_id = app_tenant()"
                        ),
                        {"d": document_id},
                    )
                else:
                    await rt.index.set_principals(
                        tenant_id, document_id, await document_principals(db, document_id)
                    )
                await db.execute(
                    text(
                        "UPDATE index_outbox SET processed_at = now()"
                        " WHERE id = :i AND tenant_id = app_tenant()"
                    ),
                    {"i": outbox_id},
                )
            done += 1
        except Exception:
            log.warning("outbox_item_failed", outbox_id=outbox_id, exc_info=True)
    return done


async def recover_jobs(engine: AsyncEngine, rt: Runtime, limit: int = 50) -> int:
    """Re-send jobs that were never picked up or whose worker died. Duplicates are harmless."""
    async with request_session(engine) as db:
        rows = (await db.execute(text("SELECT * FROM atlas_due_jobs(:n)"), {"n": limit})).all()
    for job_id, tenant_id in rows:
        rt.dispatch(tenant_id, job_id)
    return len(rows)
