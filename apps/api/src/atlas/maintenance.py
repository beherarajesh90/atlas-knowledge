"""Background maintenance: apply index changes, re-send stuck ingestion jobs, purge deleted
documents, and remove what is past its time.

Run:  python -m atlas.maintenance
"""

import asyncio
import time

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from atlas import purge
from atlas.config import Settings, get_settings
from atlas.connectors import sync as connectors
from atlas.ingestion.pipeline import recover_jobs, relay_outbox
from atlas.ingestion.runtime import Runtime, build_runtime
from atlas.ingestion.sealed import check_at_startup
from atlas.observability.logging import configure_logging
from atlas.rag import gaps
from atlas.usage import prune as prune_usage

log = structlog.get_logger()


async def _sync_sources(
    engine: AsyncEngine, rt: Runtime, settings: Settings, interval: float
) -> None:
    while True:
        try:
            if ran := await connectors.run_due(engine, rt, settings):
                log.info("connectors_synced", sources=ran)
        except Exception:
            log.warning("connector_error", exc_info=True)
        await asyncio.sleep(interval)


async def main(interval: float = 5.0) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    rt = build_runtime(settings)
    await check_at_startup(rt.store)
    engine = create_async_engine(settings.database_url, poolclass=NullPool, hide_parameters=True)
    log.info("maintenance_started")
    # On its own: a share that hangs, or a large first import, mustn't stop deletion.
    sources = asyncio.create_task(_sync_sources(engine, rt, settings, interval))
    next_prune = 0.0
    while True:
        if time.monotonic() >= next_prune:
            next_prune = time.monotonic() + 3600  # hourly is enough; a failure waits for the next
            try:
                removed = await prune_usage(engine, settings.usage_retention_days)
                if removed:
                    log.info("usage_pruned", rows=removed, days=settings.usage_retention_days)
            except Exception:
                log.warning("usage_prune_error", exc_info=True)
            try:
                expired = await gaps.prune(engine)
                if expired:
                    log.info("content_gaps_pruned", rows=expired, days=gaps.KEPT_DAYS)
            except Exception:
                log.warning("content_gaps_prune_error", exc_info=True)
            try:
                forgotten = await purge.apply_retention(engine)
                if forgotten:
                    log.info("conversations_removed_by_retention", rows=forgotten)
            except Exception:
                log.warning("retention_error", exc_info=True)
        try:
            applied = await relay_outbox(engine, rt)
            resent = await recover_jobs(engine, rt)
            if applied or resent:
                log.info("maintenance_tick", index_changes=applied, jobs_resent=resent)
        except Exception:
            log.warning("maintenance_error", exc_info=True)
        try:  # on its own, so trouble with the index or the queue doesn't stop deletion
            if purged := await purge.purge_due(engine, rt, settings.purge_ledger):
                log.info("documents_purged", count=purged)
        except Exception:
            log.warning("purge_error", exc_info=True)
        if sources.done():  # it loops for ever, so this is a crash
            sources.result()
        await asyncio.sleep(interval)


if __name__ == "__main__":
    asyncio.run(main())
