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

router = APIRouter(prefix="/health", tags=["health"])
log = structlog.get_logger()

Check = Callable[[Settings], Awaitable[None]]


async def check_postgres(settings: Settings) -> None:
    if not settings.database_url:
        raise RuntimeError("not configured")
    engine = create_async_engine(settings.database_url)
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
    async with httpx.AsyncClient(timeout=settings.readiness_timeout_seconds) as client:
        (await client.get(f"{settings.qdrant_url.rstrip('/')}/readyz")).raise_for_status()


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


async def _run(name: str, check: Check, settings: Settings) -> tuple[str, bool]:
    try:
        await asyncio.wait_for(check(settings), timeout=settings.readiness_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - any failure means "not ready"
        log.warning("readiness_check_failed", dependency=name, error_type=type(exc).__name__)
        return name, False
    return name, True


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(settings: Settings = Depends(get_settings)) -> JSONResponse:
    # Only the engine that holds the index is checked; the other one may not be running at all.
    unused = {"opensearch", "qdrant"} - {settings.search_backend}
    active = {n: c for n, c in CHECKS.items() if n not in unused}
    results = await asyncio.gather(*(_run(n, c, settings) for n, c in active.items()))
    deps = {name: ("ok" if ok else "unavailable") for name, ok in results}
    all_ok = all(ok for _, ok in results)
    return JSONResponse(
        status_code=200 if all_ok else 503,
        content={"status": "ok" if all_ok else "degraded", "dependencies": deps},
    )
