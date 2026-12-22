"""Dramatiq worker entry point.

Phase 0 only registers a ping actor. It exists to prove the queue works end to end, including the
Windows spike called out in the plan. Ingestion actors arrive in Phase 2.

Run:  dramatiq atlas.worker --processes 1 --threads 2
"""

import dramatiq
import structlog
from dramatiq.brokers.redis import RedisBroker

from atlas.config import get_settings

settings = get_settings()
dramatiq.set_broker(RedisBroker(url=settings.redis_url or "redis://localhost:6379/0"))  # type: ignore[no-untyped-call]
log = structlog.get_logger()


@dramatiq.actor(max_retries=3, min_backoff=1000, max_backoff=30000)
def ping(message: str = "pong") -> None:
    log.info("worker_ping", message=message)
