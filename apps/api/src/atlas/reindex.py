"""Rebuild the search index from Postgres.

The index holds nothing that is not derived: passage text and sections are in the `chunks`
table, the sharing rules are in `document_acl`, and vectors are recomputed from the text. So a
lost or damaged index is rebuilt, not restored.

Run:  python -m atlas.reindex [--wipe] [--batch 100]

  --wipe   delete the index first. Search returns nothing until the rebuild reaches each
           document. Without it, passages are written over the existing index, which is enough
           after a restore and when nothing in the index is thought to be wrong.

Use a new ATLAS_INDEX_NAME (and re-run this) when the embedding model changes: an index holds
vectors from one model only, and the server refuses to mix them.
"""

import argparse
import asyncio
import time
import uuid

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from atlas.config import get_settings
from atlas.db.session import request_session
from atlas.ingestion.chunking import opening_of
from atlas.ingestion.index import IndexedChunk
from atlas.ingestion.outbox import document_principals
from atlas.ingestion.runtime import Runtime, build_runtime
from atlas.observability.logging import configure_logging

log = structlog.get_logger()
EMBED_BATCH = 64


async def reindex_document(
    engine: AsyncEngine,
    rt: Runtime,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> int:
    """Write one document's current version to the index. Returns the passages written."""
    async with request_session(engine, tenant_id=tenant_id) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id, ordinal, text, section FROM chunks"
                    " WHERE version_id = :v AND tenant_id = app_tenant() ORDER BY ordinal"
                ),
                {"v": version_id},
            )
        ).all()
        principals = await document_principals(db, document_id)
    if not rows:
        return 0
    # The same input the ingestion used, so a rebuilt vector equals the original.
    characters = (rt.settings or get_settings()).index_opening_chars
    opening = opening_of(rows[0][2], characters) if characters else ""
    indexed_text = [f"{opening}\n{body}" if opening and o else body for _id, o, body, _s in rows]
    inputs = [
        f"{section}\n{body}" if section else body
        for (_id, _o, _t, section), body in zip(rows, indexed_text, strict=True)
    ]
    vectors: list[list[float]] = []
    for i in range(0, len(inputs), EMBED_BATCH):
        vectors += await rt.embedder.embed_documents(inputs[i : i + EMBED_BATCH])
    await rt.index.upsert(
        [
            IndexedChunk(
                chunk_id=chunk_pk,
                tenant_id=tenant_id,
                document_id=document_id,
                version_id=version_id,
                ordinal=ordinal,
                text=indexed,
                section=section,
                principals=principals,
                embedding=vec,
            )
            for (chunk_pk, ordinal, _body, section), indexed, vec in zip(
                rows, indexed_text, vectors, strict=True
            )
        ]
    )
    return len(rows)


async def reindex_all(engine: AsyncEngine, rt: Runtime, batch: int = 100) -> tuple[int, int]:
    """Returns (documents, passages) written."""
    await rt.index.ensure()
    documents = passages = 0
    after: uuid.UUID | None = None
    while True:
        async with request_session(engine) as db:
            work = (
                await db.execute(
                    text("SELECT * FROM atlas_index_work(:a, :n)"), {"a": after, "n": batch}
                )
            ).all()
        if not work:
            return documents, passages
        for tenant_id, document_id, version_id in work:
            try:
                passages += await reindex_document(engine, rt, tenant_id, document_id, version_id)
                documents += 1
            except Exception:
                log.warning("reindex_document_failed", document_id=str(document_id), exc_info=True)
        after = work[-1][1]
        log.info("reindex_progress", documents=documents, passages=passages)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild the search index from Postgres.")
    parser.add_argument("--wipe", action="store_true", help="delete the index before rebuilding")
    parser.add_argument("--batch", type=int, default=100)
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level)
    rt = build_runtime(settings)
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    started = time.monotonic()
    if args.wipe:
        await rt.index.drop()  # type: ignore[attr-defined]
        log.info("index_deleted", index=settings.index_name)
    documents, passages = await reindex_all(engine, rt, args.batch)
    log.info(
        "reindex_done",
        documents=documents,
        passages=passages,
        seconds=round(time.monotonic() - started, 1),
    )
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
