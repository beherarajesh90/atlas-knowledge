"""The step after text is indexed: have a vision model describe the pictures in a file.

It runs only when a vision model is configured and the workspace turned descriptions on. The file
is already searchable when this starts, so a slow or missing model delays nothing that works
without it, and no failure here fails the file: it becomes a sentence in the file's notes.
"""

import time
import uuid
from collections.abc import Awaitable, Callable

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from atlas.config import Settings, get_settings
from atlas.db.session import request_session
from atlas.ingestion.chunking import chunk_id, indexed_body, opening_of
from atlas.ingestion.index import IndexedChunk
from atlas.ingestion.outbox import document_principals, notify_index
from atlas.ingestion.parser_client import ParserUnavailable, extract_pictures
from atlas.ingestion.parsers import ParseError
from atlas.ingestion.parsers.ocr import IMAGE_MIMES
from atlas.ingestion.runtime import Runtime
from atlas.observability.spans import span
from atlas.rag.llm import LLMError
from atlas.rag.vision import vision_destination
from atlas.usage import Pricing, cost_of, pricing_from

log = structlog.get_logger()

Renew = Callable[[], Awaitable[None]]


async def _workspace_wants(
    engine: AsyncEngine, tenant_id: uuid.UUID, destination: str | None
) -> tuple[bool, int, int]:
    """(switch on, descriptions allowed per day, descriptions already made in the last day)

    The switch counts only if the admin confirmed the place pictures would go to right now.
    """
    async with request_session(engine, tenant_id=tenant_id) as db:
        row = (
            await db.execute(
                text(
                    "SELECT describe_images AND describe_images_to IS NOT DISTINCT FROM :dest,"
                    " describe_images_per_day FROM tenant_settings"
                    " WHERE tenant_id = app_tenant()"
                ),
                {"dest": destination},
            )
        ).first()
        if row is None or not row[0] or destination is None:
            return False, 0, 0
        used = (
            await db.execute(
                text(
                    "SELECT count(*) FROM description_events WHERE tenant_id = app_tenant()"
                    " AND created_at > now() - interval '1 day'"
                )
            )
        ).scalar_one()
    return True, int(row[1]), int(used)


async def _record(
    engine: AsyncEngine,
    tenant_id: uuid.UUID,
    version_id: uuid.UUID,
    status: str,
    model: str,
    settings: Settings,
    usage: object,
    latency_ms: int,
) -> None:
    from atlas.rag.llm import Usage

    u = usage if isinstance(usage, Usage) else Usage()
    pricing = Pricing(settings.vision_provider, pricing_from(settings).per_million)
    cost, source = cost_of(pricing, model, u)
    async with request_session(engine, tenant_id=tenant_id) as db:
        await db.execute(
            text(
                "INSERT INTO description_events (tenant_id, version_id, status, model,"
                " prompt_tokens, completion_tokens, cost_usd, cost_source, latency_ms)"
                " VALUES (app_tenant(), :v, :s, :m, :pt, :ct, :c, :src, :ms)"
            ),
            {
                "v": version_id,
                "s": status,
                "m": model,
                "pt": u.prompt_tokens,
                "ct": u.completion_tokens,
                "c": cost,
                "src": source,
                "ms": latency_ms,
            },
        )


async def describe_pictures(
    engine: AsyncEngine,
    rt: Runtime,
    settings: Settings,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    mime: str,
    filename: str | None,
    data: bytes,
    renew: Renew,
    deadline: float | None = None,
) -> None:
    describer = rt.describer
    # Only images and PDFs can hold pictures. Asking the parser about anything else is wasted
    # work, and the parser's recognition slot is the scarcest thing in the system.
    if describer is None or not (mime in IMAGE_MIMES or mime == "application/pdf"):
        return
    on, per_day, used = await _workspace_wants(engine, tenant_id, vision_destination(settings))
    if not on:
        return
    notes: list[str] = []
    try:
        pictures, more = await extract_pictures(
            settings, mime, data, filename, progress=renew, deadline=deadline
        )
        notes += more
    except (ParseError, ParserUnavailable):
        log.info("pictures_unavailable", version_id=str(version_id))
        await _add_notes(
            engine,
            tenant_id,
            version_id,
            ["The pictures in this file could not be examined."],
            None,
        )
        return
    if not pictures:
        await _add_notes(engine, tenant_id, version_id, notes, None)
        return

    written: list[tuple[int | None, str]] = []
    failed = skipped_for_cap = 0
    began = time.monotonic()
    for index, picture in enumerate(pictures):
        if used >= per_day:
            skipped_for_cap = len(pictures) - index
            break
        now = time.monotonic()
        out_of_time = now - began > settings.vision_file_budget_seconds or (
            deadline is not None and now + settings.vision_timeout_seconds > deadline
        )
        if out_of_time:
            notes.append(f"{len(pictures) - index} pictures were not described (it took too long).")
            break
        await renew()
        used += 1
        try:
            with span("model.describe", model=describer.model):
                got = await describer.describe(picture.png)
        except LLMError as exc:
            failed += 1
            log.info("description_failed", code=exc.code, version_id=str(version_id))
            await _record(
                engine, tenant_id, version_id, "failed", describer.model, settings, None, 0
            )
            continue
        await _record(
            engine,
            tenant_id,
            version_id,
            "described" if got.text else "not_a_chart",
            describer.model,
            settings,
            got.usage,
            got.latency_ms,
        )
        if got.text:
            written.append((picture.page, got.text))
    if skipped_for_cap:
        notes.append(
            f"{skipped_for_cap} pictures were not described"
            " (this workspace reached its daily limit of descriptions)."
        )
    if failed:
        notes.append(
            "One picture could not be described."
            if failed == 1
            else f"{failed} pictures could not be described."
        )
    await renew()
    await _store(engine, rt, tenant_id, document_id, version_id, written, describer.model, notes)


async def _add_notes(
    engine: AsyncEngine,
    tenant_id: uuid.UUID,
    version_id: uuid.UUID,
    notes: list[str],
    model: str | None,
) -> None:
    if not notes and model is None:
        return
    async with request_session(engine, tenant_id=tenant_id) as db:
        await db.execute(
            text(
                "UPDATE document_versions"
                " SET description_model = COALESCE(CAST(:m AS text), description_model),"
                " parse_notes = NULLIF(concat_ws(E'\\n', parse_notes, CAST(:n AS text)), '')"
                " WHERE id = :v AND tenant_id = app_tenant()"
            ),
            {
                "v": version_id,
                "m": model,
                "n": "\n".join(notes),
            },
        )


async def _store(
    engine: AsyncEngine,
    rt: Runtime,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    written: list[tuple[int | None, str]],
    model: str,
    notes: list[str],
) -> None:
    if not written:
        await _add_notes(engine, tenant_id, version_id, notes, None)
        return
    characters = (rt.settings or get_settings()).index_opening_chars
    async with request_session(engine, tenant_id=tenant_id) as db:
        first = (
            await db.execute(
                text(
                    "SELECT text FROM chunks WHERE version_id = :v AND ordinal = 0"
                    " AND extraction IS DISTINCT FROM 'described'"
                    " AND tenant_id = app_tenant()"
                ),
                {"v": version_id},
            )
        ).scalar_one_or_none()
    opening = opening_of(first or "", characters)
    # A description never is ordinal 0 when there is an opening to take from ordinal 0.
    search_text = [indexed_body(body, 1, opening) for _, body in written]
    with span("embed.documents", model=rt.embedder.model_id, texts=len(search_text)):
        vectors = await rt.embedder.embed_documents(search_text)
    async with request_session(engine, tenant_id=tenant_id) as db:
        current = (
            await db.execute(
                text(
                    "SELECT current_version_id FROM documents"
                    " WHERE id = :d AND tenant_id = app_tenant() AND status <> 'deleted'"
                ),
                {"d": document_id},
            )
        ).scalar_one_or_none()
        if current != version_id:
            return  # a newer version replaced this one while the model worked
        start = (
            await db.execute(
                text(
                    "SELECT COALESCE(max(ordinal), -1) + 1 FROM chunks"
                    " WHERE version_id = :v AND tenant_id = app_tenant()"
                ),
                {"v": version_id},
            )
        ).scalar_one()
        principals = await document_principals(db, document_id)
        indexed: list[IndexedChunk] = []
        for offset, ((page, body), read, vec) in enumerate(
            zip(written, search_text, vectors, strict=True)
        ):
            ordinal = int(start) + offset
            cid = chunk_id(version_id, ordinal, body)
            await db.execute(
                text(
                    "INSERT INTO chunks (id, tenant_id, document_id, version_id, ordinal, text,"
                    " section, page, extraction, content_hash) VALUES (:id, app_tenant(), :d, :v,"
                    " :o, :t, NULL, :p, 'described', md5(:t)) ON CONFLICT (id) DO NOTHING"
                ),
                {"id": cid, "d": document_id, "v": version_id, "o": ordinal, "t": body, "p": page},
            )
            indexed.append(
                IndexedChunk(
                    chunk_id=cid,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    version_id=version_id,
                    ordinal=ordinal,
                    text=read,
                    section=None,
                    principals=principals,
                    embedding=vec,
                )
            )
        await db.execute(
            text(
                "UPDATE document_versions SET description_model = CAST(:m AS text),"
                " parse_notes = NULLIF(concat_ws(E'\\n', parse_notes, CAST(:n AS text)), '')"
                " WHERE id = :v AND tenant_id = app_tenant()"
            ),
            {"v": version_id, "m": model, "n": "\n".join(notes)},
        )
    await rt.index.upsert(indexed)
    # After the upsert, as in the main pipeline: if access changed while the model worked, the
    # refresh is relayed once these entries exist, so they never keep stale access.
    async with request_session(engine, tenant_id=tenant_id) as db:
        await notify_index(db, [document_id], "refresh_acl")
