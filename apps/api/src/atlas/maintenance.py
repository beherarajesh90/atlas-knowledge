"""Background maintenance: apply index changes and re-send stuck ingestion jobs.

Run:  python -m atlas.maintenance
"""

import asyncio

import structlog
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from atlas.config import get_settings
from atlas.ingestion.pipeline import recover_jobs, relay_outbox
from atlas.ingestion.runtime import build_runtime
from atlas.observability.logging import configure_logging

log = structlog.get_logger()


async def main(interval: float = 5.0) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    rt = build_runtime(settings)
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    log.info("maintenance_started")
    while True:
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
