"""Audit events. Written in their own transaction so a denied or failed action is still recorded."""

import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.db.session import request_session

_INSERT = text(
    "INSERT INTO audit_events (tenant_id, actor_id, action, resource_type, resource_id, outcome,"
    " correlation_id, detail) VALUES (:tenant_id, :actor_id, :action, :resource_type,"
    " :resource_id, :outcome, :correlation_id, CAST(:detail AS jsonb))"
)


def _params(
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: str,
    resource_type: str,
    resource_id: str | None,
    outcome: str,
    correlation_id: str | None,
    detail: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "actor_id": actor_id,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "outcome": outcome,
        "correlation_id": correlation_id,
        "detail": json.dumps(detail or {}),
    }


async def audit_in(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "success",
    correlation_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Record inside the caller's transaction: the event commits or rolls back with the change."""
    await session.execute(
        _INSERT,
        _params(
            tenant_id, actor_id, action, resource_type, resource_id, outcome, correlation_id, detail
        ),
    )


async def audit_separately(
    engine: AsyncEngine,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "denied",
    correlation_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Record in a new transaction, used for denials where the main transaction rolls back."""
    async with request_session(engine, user_id=actor_id, tenant_id=tenant_id) as session:
        await audit_in(
            session,
            tenant_id=tenant_id,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            correlation_id=correlation_id,
            detail=detail,
        )
