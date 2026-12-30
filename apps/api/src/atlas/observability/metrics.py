"""`/metrics` in the Prometheus text format, written by hand.

Behind a token, and off until one is set. Numbers and fixed words only: no workspace, person,
document, address or path appears, so whoever scrapes it learns how busy and how healthy the
server is and nothing about what is in it.
"""

import asyncio
import hmac
import time

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from atlas import __version__, health
from atlas.config import Settings, get_settings

log = structlog.get_logger()
router = APIRouter()

# Metric, its help line, and the statuses it is split by (none for a single number). Every series
# is printed even at zero, so that an alert can tell "none" from "gone".
DATABASE: dict[str, tuple[str, tuple[str, ...]]] = {
    "workspaces": ("Workspaces.", ()),
    "documents": ("Documents.", ("active", "archived", "deleted")),
    "ingestion_jobs": ("Ingestion jobs.", ("queued", "running", "succeeded", "failed")),
    "ingestion_oldest_queued_seconds": ("Age of the oldest job still waiting.", ()),
    "index_outbox_pending": ("Changes not yet applied to the search index.", ()),
    "index_outbox_oldest_seconds": ("Age of the oldest change not yet applied.", ()),
    "connector_sources": ("Connector sources.", ("new", "ok", "paused", "error", "off")),
    "purge_pending": ("Documents waiting to be purged.", ()),
    "answers_last_hour": (
        "Answers started in the last hour.",
        ("started", "complete", "abstained", "ungrounded", "failed", "cancelled"),
    ),
}
CLASSES = ("2xx", "3xx", "4xx", "5xx")


class HttpStats:
    """What this process has answered since it started."""

    def __init__(self) -> None:
        self.by_class = dict.fromkeys(CLASSES, 0)
        self.seconds = 0.0


class CountRequests:
    def __init__(self, app: ASGIApp, stats: HttpStats) -> None:
        self.app = app
        self.stats = stats

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.monotonic()
        status = 500  # unless a response begins

        async def watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            name = f"{status // 100}xx"
            self.stats.by_class[name] = self.stats.by_class.get(name, 0) + 1
            self.stats.seconds += time.monotonic() - started


def _series(out: list[str], name: str, kind: str, about: str, values: dict[str, float]) -> None:
    out.append(f"# HELP atlas_{name} {about}")
    out.append(f"# TYPE atlas_{name} {kind}")
    for labels, value in values.items():
        out.append(f"atlas_{name}{labels} {value:g}")


async def _totals(engine: AsyncEngine) -> dict[tuple[str, str], float]:
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT metric, status, value FROM atlas_metrics()"))
        return {(r[0], r[1]): float(r[2]) for r in rows}


async def render(settings: Settings, engine: AsyncEngine, stats: HttpStats) -> str:
    out: list[str] = []
    _series(out, "build_info", "gauge", "Version.", {f'{{version="{__version__}"}}': 1})
    up = await health.dependencies(settings)
    _series(
        out,
        "dependency_up",
        "gauge",
        "Whether a dependency answers.",
        {f'{{dependency="{n}"}}': float(ok) for n, ok in up.items()},
    )
    try:
        totals = await asyncio.wait_for(_totals(engine), settings.readiness_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - the rest is still worth reporting
        log.warning("metrics_totals_failed", error_type=type(exc).__name__)
        totals = None
    if totals is not None:  # left out, not zeroed, when they couldn't be counted
        for name, (about, statuses) in DATABASE.items():
            values = (
                {f'{{status="{s}"}}': totals.get((name, s), 0.0) for s in statuses}
                if statuses
                else {"": totals.get((name, ""), 0.0)}
            )
            _series(out, name, "gauge", about, values)
    _series(
        out,
        "http_requests_total",
        "counter",
        "Requests answered by this process.",
        {f'{{code="{c}"}}': stats.by_class[c] for c in CLASSES},
    )
    _series(
        out,
        "http_request_seconds_total",
        "counter",
        "Time spent answering them.",
        {"": stats.seconds},
    )
    return "\n".join(out) + "\n"


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request, settings: Settings = Depends(get_settings)) -> Response:
    token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
    if not token:
        return PlainTextResponse("Not found", status_code=404)
    given = request.headers.get("authorization", "")
    if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
        return PlainTextResponse("Unauthorized", status_code=401)
    body = await render(settings, request.app.state.engine, request.app.state.http_stats)
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8")
