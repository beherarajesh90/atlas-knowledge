"""Liveness and per-dependency readiness.

Readiness reports each dependency separately so an operator can see which one is down.
Responses carry status words only: no hostnames, credentials or driver error text.
"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import structlog
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from atlas.config import Settings, get_settings
from atlas.ingestion.runtime import make_index

router = APIRouter(prefix="/health", tags=["health"])
log = structlog.get_logger()

Check = Callable[[Settings], Awaitable[None]]


async def check_postgres(settings: Settings) -> None:
    if not settings.database_url:
        raise RuntimeError("not configured")
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()


async def check_redis(settings: Settings) -> None:
    if not settings.redis_url:
        raise RuntimeError("not configured")
    client = Redis.from_url(settings.redis_url)
    try:
        await client.ping()
    finally:
        await client.aclose()


async def check_opensearch(settings: Settings) -> None:
    async with httpx.AsyncClient(timeout=settings.readiness_timeout_seconds) as client:
        resp = await client.get(f"{settings.opensearch_url.rstrip('/')}/_cluster/health")
        resp.raise_for_status()
        if resp.json().get("status") == "red":
            raise RuntimeError("cluster red")


async def check_qdrant(settings: Settings) -> None:
    # Not /readyz: Qdrant answers that without a key, so a wrong key would still look ready.
    headers = {"api-key": settings.qdrant_api_key} if settings.qdrant_api_key else {}
    async with httpx.AsyncClient(timeout=settings.readiness_timeout_seconds) as client:
        url = f"{settings.qdrant_url.rstrip('/')}/collections"
        (await client.get(url, headers=headers)).raise_for_status()


async def check_storage(settings: Settings) -> None:
    if not settings.storage_health_url:
        raise RuntimeError("not configured")
    async with httpx.AsyncClient(timeout=settings.readiness_timeout_seconds) as client:
        resp = await client.get(settings.storage_health_url)
        resp.raise_for_status()


CHECKS: dict[str, Check] = {
    "postgres": check_postgres,
    "opensearch": check_opensearch,
    "qdrant": check_qdrant,
    "redis": check_redis,
    "storage": check_storage,
}


async def has_documents(settings: Settings) -> bool:
    """Whether any document should be in the search index. The function sees every workspace,
    which the app role cannot do by reading the tables."""
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT 1 FROM atlas_index_work(NULL, 1)"))
            return rows.first() is not None
    finally:
        await engine.dispose()


async def index_warnings(settings: Settings) -> list[str]:
    """An empty index behind stored documents answers every question with nothing, which looks
    healthy. It is what happens after switching `ATLAS_SEARCH_BACKEND` without a rebuild."""

    async def look() -> bool:
        return await make_index(settings, "").is_empty() and await has_documents(settings)

    try:
        empty = await asyncio.wait_for(look(), timeout=settings.readiness_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - a warning must never make the service unready
        log.warning("index_warning_check_failed", error_type=type(exc).__name__)
        return []
    if not empty:
        return []
    log.warning(
        "search_index_empty", backend=settings.search_backend, fix="python -m atlas.reindex --wipe"
    )
    return ["search_index_empty"]


async def _run(name: str, check: Check, settings: Settings) -> tuple[str, bool]:
    try:
        await asyncio.wait_for(check(settings), timeout=settings.readiness_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - any failure means "not ready"
        log.warning("readiness_check_failed", dependency=name, error_type=type(exc).__name__)
        return name, False
    return name, True


async def dependencies(settings: Settings) -> dict[str, bool]:
    """Whether each dependency in use answers."""
    # Only the engine that holds the index is checked; the other one may not be running at all.
    unused = {"opensearch", "qdrant"} - {settings.search_backend}
    active = {n: c for n, c in CHECKS.items() if n not in unused}
    return dict(await asyncio.gather(*(_run(n, c, settings) for n, c in active.items())))


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(settings: Settings = Depends(get_settings)) -> JSONResponse:
    up = await dependencies(settings)
    deps = {name: ("ok" if ok else "unavailable") for name, ok in up.items()}
    all_ok = all(up.values())
    content: dict[str, object] = {"status": "ok" if all_ok else "degraded", "dependencies": deps}
    if all_ok and (warnings := await index_warnings(settings)):
        content["warnings"] = warnings
    return JSONResponse(status_code=200 if all_ok else 503, content=content)
