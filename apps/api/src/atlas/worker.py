"""Dramatiq worker entry point.

Run:  dramatiq atlas.worker --processes 1 --threads 2
The maintenance loop (outbox relay, stuck-job sweeper) is separate: python -m atlas.maintenance
"""

import asyncio
import uuid

import dramatiq
import structlog
from dramatiq.brokers.redis import RedisBroker

from atlas.config import get_settings
from atlas.ingestion.pipeline import process_job
from atlas.ingestion.runtime import build_runtime
from atlas.observability.tracing import setup_provider

settings = get_settings()
setup_provider(settings.model_copy(update={"otel_service_name": "atlas-worker"}))
dramatiq.set_broker(RedisBroker(url=settings.redis_url or "redis://localhost:6379/0"))  # type: ignore[no-untyped-call]
log = structlog.get_logger()


# A scanned file can take several minutes in text recognition, so the limit is set on purpose.
@dramatiq.actor(max_retries=3, min_backoff=1000, max_backoff=30000, time_limit=15 * 60 * 1000)
def ping(message: str = "pong") -> None:
    log.info("worker_ping", message=message)


_runtime = None


async def _ingest(tenant_id: str, job_id: str) -> str:
    global _runtime
    if _runtime is None:
        _runtime = build_runtime(settings)
    # Each call has its own event loop, so connections are not pooled across calls.
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(settings.database_url, poolclass=NullPool, hide_parameters=True)
    try:
        return await process_job(engine, _runtime, uuid.UUID(tenant_id), uuid.UUID(job_id))
    finally:
        await engine.dispose()


@dramatiq.actor(max_retries=5, min_backoff=2000, max_backoff=60000)
def ingest_document(tenant_id: str, job_id: str) -> None:
    outcome = asyncio.run(_ingest(tenant_id, job_id))
    log.info("ingest_done", job_id=job_id, outcome=outcome)
    if outcome == "retry":
        # Raising hands the retry to Dramatiq's backoff. The job row is already back in 'queued'.
        raise RuntimeError("ingestion failed, will retry")
