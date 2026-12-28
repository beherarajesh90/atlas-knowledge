"""Background maintenance: apply index changes, re-send stuck ingestion jobs, prune old usage.

Run:  python -m atlas.maintenance
"""

import asyncio
import time

import structlog
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from atlas.config import get_settings
from atlas.ingestion.pipeline import recover_jobs, relay_outbox
from atlas.ingestion.runtime import build_runtime
from atlas.observability.logging import configure_logging
from atlas.rag import gaps
from atlas.usage import prune

log = structlog.get_logger()


async def main(interval: float = 5.0) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    rt = build_runtime(settings)
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    log.info("maintenance_started")
    next_prune = 0.0
    while True:
        if time.monotonic() >= next_prune:
            next_prune = time.monotonic() + 3600  # hourly is enough; a failure waits for the next
            try:
                removed = await prune(engine, settings.usage_retention_days)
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
            applied = await relay_outbox(engine, rt)
            resent = await recover_jobs(engine, rt)
            if applied or resent:
                log.info("maintenance_tick", index_changes=applied, jobs_resent=resent)
        except Exception:
            log.warning("maintenance_error", exc_info=True)
        await asyncio.sleep(interval)


if __name__ == "__main__":
    asyncio.run(main())
