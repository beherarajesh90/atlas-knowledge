"""Keys a person makes for a tool of theirs. They work on the MCP endpoint and nowhere else."""

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.auth.deps import RequestContext
from atlas.authz.policy import can_read_content_by_role
from atlas.db.session import request_session

PREFIX = "atlas_"
MAX_DAYS = 90
# Anything else is refused without a database lookup.
_SHAPE = re.compile(PREFIX + r"[A-Za-z0-9_-]{43}")


def new_key() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


@dataclass(frozen=True)
class KeyHolder:
    key_id: uuid.UUID
    ctx: RequestContext


async def live_role(db: AsyncSession, key_id: uuid.UUID) -> str | None:
    """The holder's role if the key may be used right now, else None. Needs the key's user and
    workspace set on the session."""
    role = (
        await db.execute(
            text(
                "SELECT m.role FROM api_keys k"
                " JOIN tenant_memberships m ON m.tenant_id = k.tenant_id"
                " AND m.user_id = k.user_id AND m.status = 'active'"
                " JOIN users u ON u.id = k.user_id AND u.status = 'active'"
                " JOIN tenant_settings s ON s.tenant_id = k.tenant_id AND s.allow_api_keys"
                " WHERE k.id = :k AND k.revoked_at IS NULL AND k.expires_at > now()"
                # A key carries no token. Someone whose access comes from the identity
                # provider, by its groups or by a synced document naming their address, must
                # have signed in lately, or it may be stale.
                " AND (u.kind = 'service' OR ((u.groups_token_at > now() - interval '24 hours'"
                " OR NOT EXISTS (SELECT 1 FROM group_memberships gm JOIN groups g"
                " ON g.id = gm.group_id AND g.external_name IS NOT NULL"
                " WHERE gm.tenant_id = k.tenant_id AND gm.user_id = k.user_id))"
                " AND (u.verified_email_at > now() - interval '24 hours'"
                " OR NOT EXISTS (SELECT 1 FROM document_acl a JOIN documents d"
                " ON d.id = a.document_id AND d.source_type = 'connector' AND d.status = 'active'"
                " WHERE a.tenant_id = k.tenant_id AND a.principal_type = 'user'"
                " AND a.principal_id = k.user_id))))"
            ),
            {"k": key_id},
        )
    ).scalar_one_or_none()
    return role if role is not None and can_read_content_by_role(role) else None


async def authenticate(engine: AsyncEngine, key: str, request_id: str | None) -> KeyHolder | None:
    """The person and workspace a key stands for, or None. Why it was refused is not said."""
    if not _SHAPE.fullmatch(key):
        return None
    async with request_session(engine) as db:
        found = (
            await db.execute(
                text("SELECT key_id, user_id, tenant_id FROM atlas_find_api_key(:h)"),
                {"h": digest(key)},
            )
        ).first()
    if found is None:
        return None
    key_id, user_id, tenant_id = found
    async with request_session(engine, user_id=user_id, tenant_id=tenant_id) as db:
        role = await live_role(db, key_id)
        if role is None:
            return None
        await db.execute(
            text(
                "UPDATE api_keys SET last_used_on = current_date WHERE id = :k"
                " AND last_used_on IS DISTINCT FROM current_date"
            ),
            {"k": key_id},
        )
    return KeyHolder(key_id, RequestContext(user_id, tenant_id, role, request_id))
