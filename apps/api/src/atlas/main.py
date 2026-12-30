from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from atlas import __version__, health
from atlas.api import mcp
from atlas.api.v1.router import router as v1_router
from atlas.config import get_settings
from atlas.db.session import make_engine
from atlas.errors import install_error_handlers
from atlas.ingestion.runtime import build_runtime
from atlas.ingestion.sealed import check_at_startup
from atlas.observability import metrics
from atlas.observability.body_limit import UploadSizeLimit
from atlas.observability.headers import SecurityHeaders
from atlas.observability.logging import configure_logging
from atlas.observability.middleware import RequestIdMiddleware
from atlas.observability.tracing import setup_tracing


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if not hasattr(app.state, "engine"):  # tests inject their own
        app.state.engine = make_engine(settings.database_url)
    if not hasattr(app.state, "runtime"):
        app.state.runtime = build_runtime(settings)
        await check_at_startup(app.state.runtime.store)
    yield
    await app.state.engine.dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title="Atlas Knowledge API",
        version=__version__,
        # Docs stay off outside development so a deployed instance hides its surface.
        docs_url="/docs" if settings.environment == "development" else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(UploadSizeLimit, max_file_bytes=settings.max_upload_bytes)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(SecurityHeaders)
    app.state.http_stats = metrics.HttpStats()
    app.add_middleware(metrics.CountRequests, stats=app.state.http_stats)
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(metrics.router)
    app.include_router(v1_router)
    app.include_router(mcp.router)
    setup_tracing(app, settings)
    return app


app = create_app()
