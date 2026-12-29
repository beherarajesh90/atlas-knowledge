"""Database sessions that carry the request context into Postgres row-level security."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine


def make_engine(url: str) -> AsyncEngine:
    # Parameters can hold passage text, so errors and logs never carry them.
    return create_async_engine(
        url, pool_size=10, max_overflow=10, pool_pre_ping=True, hide_parameters=True
    )


@asynccontextmanager
async def request_session(
    engine: AsyncEngine, *, user_id: uuid.UUID | None = None, tenant_id: uuid.UUID | None = None
) -> AsyncIterator[AsyncSession]:
    """One transaction with app.user_id and app.tenant_id set for its duration only.

    The settings are transaction-local (set_config(..., true)), so a pooled connection can never
    carry one request's tenant into the next. With neither set, every policy matches nothing.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        await session.execute(
            text(
                "SELECT set_config('app.user_id', :u, true), set_config('app.tenant_id', :t, true)"
            ),
            {"u": str(user_id) if user_id else "", "t": str(tenant_id) if tenant_id else ""},
        )
        yield session
