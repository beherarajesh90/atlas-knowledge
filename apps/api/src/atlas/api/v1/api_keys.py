"""Making and revoking API keys. A member manages their own; an admin can list and revoke them
all. Nobody can read a key after it was made, because only its hash is kept."""

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.audit import audit_in
from atlas.auth import api_keys
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz.policy import can_manage_workspace, can_read_content_by_role
from atlas.errors import ProblemError, forbidden, not_found

router = APIRouter(tags=["api keys"])

PER_PERSON = 10


class KeyOut(BaseModel):
    id: uuid.UUID
    name: str
    ending: str  # the last characters, to tell keys apart
    created_at: datetime
    expires_at: datetime
    revoked: bool
    expired: bool
    last_used_on: date | None
    owner: str | None = None  # the owner's address, shown to admins only


class KeysOut(BaseModel):
    allowed: bool  # the workspace's switch
    keys: list[KeyOut]


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    days: int = Field(30, ge=1, le=api_keys.MAX_DAYS)


class NewKeyOut(KeyOut):
    key: str  # shown this once


_COLUMNS = (
    "k.id, k.name, k.ending, k.created_at, k.expires_at, k.revoked_at IS NOT NULL,"
    " k.expires_at <= now(), k.last_used_on"
)


def _out(row: tuple, owner: str | None = None) -> KeyOut:  # type: ignore[type-arg]
    return KeyOut(
        id=row[0],
        name=row[1],
        ending=row[2],
        created_at=row[3],
        expires_at=row[4],
        revoked=row[5],
        expired=row[6],
        last_used_on=row[7],
        owner=owner,
    )


async def _allowed(db: AsyncSession) -> bool:
    return bool(
        (
            await db.execute(
                text("SELECT allow_api_keys FROM tenant_settings WHERE tenant_id = app_tenant()")
            )
        ).scalar_one_or_none()
    )


async def _require_room(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('keys:' || CAST(:u AS text)))"),
        {"u": str(user_id)},
    )
    live = (
        await db.execute(
            text(
                "SELECT count(*) FROM api_keys WHERE tenant_id = app_tenant()"
                " AND user_id = :u AND revoked_at IS NULL AND expires_at > now()"
            ),
            {"u": user_id},
        )
    ).scalar_one()
    if live >= PER_PERSON:
        raise ProblemError(
            409, "too_many_keys", "Too many keys", "Revoke a key you don't use, then try again."
        )


async def _audit(
    db: AsyncSession,
    ctx: RequestContext,
    action: str,
    key_id: uuid.UUID,
    for_user: uuid.UUID | None = None,
) -> None:
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action=action,
        resource_type="api_key",
        resource_id=str(key_id),
        correlation_id=ctx.request_id,
        # Whose key it is, when an admin makes one for a service account.
        detail={"user_id": str(for_user)} if for_user else None,
    )


# So that a pile of old keys can never push one that still works off the list.
_LIVE_FIRST = "(k.revoked_at IS NULL AND k.expires_at > now()) DESC, k.created_at DESC"


@router.get("/api-keys", response_model=KeysOut)
async def own_keys(ctx: RequestContext = Depends(get_context), db: AsyncSession = DB) -> KeysOut:
    rows = (
        await db.execute(
            text(
                f"SELECT {_COLUMNS} FROM api_keys k WHERE k.tenant_id = app_tenant()"
                f" AND k.user_id = app_user() ORDER BY {_LIVE_FIRST} LIMIT 100"
            )
        )
    ).all()
    return KeysOut(allowed=await _allowed(db), keys=[_out(tuple(r)) for r in rows])


@router.post("/api-keys", response_model=NewKeyOut, status_code=201)
async def create_key(
    body: KeyIn, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> NewKeyOut:
    if not can_read_content_by_role(ctx.role):
        raise forbidden("Your role can't read document content, so it can't have a key for it.")
    if not await _allowed(db):
        raise forbidden("This workspace doesn't allow API keys.")
    await _require_room(db, ctx.user_id)
    return await _new_key(db, ctx, ctx.user_id, body)


async def _new_key(
    db: AsyncSession, ctx: RequestContext, user_id: uuid.UUID, body: KeyIn
) -> NewKeyOut:
    key = api_keys.new_key()
    row = (
        await db.execute(
            text(
                "INSERT INTO api_keys AS k (tenant_id, user_id, name, key_hash, ending,"
                " expires_at) VALUES (app_tenant(), :u, :n, :h, :e,"
                f" now() + make_interval(days => :d)) RETURNING {_COLUMNS}"
            ),
            {
                "u": user_id,
                "n": body.name,
                "h": api_keys.digest(key),
                "e": key[-4:],
                "d": body.days,
            },
        )
    ).one()
    await _audit(db, ctx, "api_key.create", row[0], user_id if user_id != ctx.user_id else None)
    return NewKeyOut(**_out(tuple(row)).model_dump(), key=key)


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_key(
    key_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> None:
    """A person's own key, or any key of the workspace for an admin."""
    mine = "" if can_manage_workspace(ctx.role) else " AND user_id = app_user()"
    done = await db.execute(
        text(
            "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, now())"
            f" WHERE id = :k AND tenant_id = app_tenant(){mine} RETURNING id"
        ),
        {"k": key_id},
    )
    if done.first() is None:
        raise not_found("key")
    await _audit(db, ctx, "api_key.revoke", key_id)


@router.get("/admin/api-keys", response_model=list[KeyOut])
async def all_keys(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[KeyOut]:
    if not can_manage_workspace(ctx.role):
        raise forbidden()
    rows = (
        await db.execute(
            text(
                f"SELECT {_COLUMNS}, u.email FROM api_keys k LEFT JOIN users u"
                " ON u.id = k.user_id WHERE k.tenant_id = app_tenant()"
                f" ORDER BY {_LIVE_FIRST} LIMIT 500"
            )
        )
    ).all()
    return [_out(tuple(r)[:8], r[8]) for r in rows]


SERVICE_ACCOUNTS = 20


class ServiceAccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)


class ServiceAccountOut(BaseModel):
    user_id: uuid.UUID
    name: str
    email: str  # a made-up address, to tell it apart where people are listed


def _require_admin(ctx: RequestContext) -> None:
    if not can_manage_workspace(ctx.role):
        raise forbidden("Only workspace admins can do this.")


@router.get("/admin/service-accounts", response_model=list[ServiceAccountOut])
async def service_accounts(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[ServiceAccountOut]:
    _require_admin(ctx)
    rows = (
        await db.execute(
            text(
                "SELECT u.id, u.display_name, u.email FROM tenant_memberships m"
                " JOIN users u ON u.id = m.user_id"
                " WHERE m.tenant_id = app_tenant() AND u.kind = 'service' ORDER BY u.display_name"
            )
        )
    ).all()
    return [ServiceAccountOut(user_id=r[0], name=r[1], email=r[2]) for r in rows]


@router.post("/admin/service-accounts", response_model=ServiceAccountOut, status_code=201)
async def create_service_account(
    body: ServiceAccountIn, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> ServiceAccountOut:
    """A member that is a program. It reads what is shared with it, through MCP, and no more."""
    _require_admin(ctx)
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('services:' || app_tenant()::text))")
    )
    if len(await service_accounts(ctx, db)) >= SERVICE_ACCOUNTS:
        raise ProblemError(
            409, "too_many_accounts", "Too many service accounts", "Remove one you don't use."
        )
    new_id = (
        await db.execute(text("SELECT atlas_create_service_account(:n)"), {"n": body.name.strip()})
    ).scalar_one()
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="service_account.create",
        resource_type="user",
        resource_id=str(new_id),
        correlation_id=ctx.request_id,
    )
    row = (
        await db.execute(text("SELECT email FROM users WHERE id = :u"), {"u": new_id})
    ).scalar_one()
    return ServiceAccountOut(user_id=new_id, name=body.name.strip(), email=row)


@router.post("/admin/service-accounts/{user_id}/keys", response_model=NewKeyOut, status_code=201)
async def create_service_key(
    user_id: uuid.UUID,
    body: KeyIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> NewKeyOut:
    _require_admin(ctx)
    found = (
        await db.execute(
            text(
                "SELECT 1 FROM tenant_memberships m JOIN users u ON u.id = m.user_id"
                " WHERE m.tenant_id = app_tenant() AND u.id = :u AND u.kind = 'service'"
            ),
            {"u": user_id},
        )
    ).first()
    if found is None:
        raise not_found("service account")
    if not await _allowed(db):
        raise forbidden("This workspace doesn't allow API keys.")
    await _require_room(db, user_id)
    return await _new_key(db, ctx, user_id, body)
