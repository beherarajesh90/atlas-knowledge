import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.audit import audit_in
from atlas.auth.deps import (
    DB,
    Identity,
    RequestContext,
    get_context,
    get_engine,
    get_identity,
)
from atlas.authz.policy import can_manage_workspace
from atlas.config import Settings, get_settings
from atlas.db.session import request_session
from atlas.errors import ProblemError, forbidden
from atlas.ingestion.outbox import notify_index

router = APIRouter(tags=["identity"])
RoleName = Literal["admin", "knowledge_manager", "employee", "auditor"]
# Deliberately light validation: the IdP owns email verification, and strict libraries reject
# valid reserved domains used in demos and tests.
Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]


class MembershipOut(BaseModel):
    tenant_id: uuid.UUID
    name: str
    role: str


class MeOut(BaseModel):
    user_id: uuid.UUID
    email: str
    memberships: list[MembershipOut]


@router.get("/me", response_model=MeOut)
async def me(
    identity: Identity = Depends(get_identity), engine: AsyncEngine = Depends(get_engine)
) -> MeOut:
    async with request_session(engine, user_id=identity.user_id) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT m.tenant_id, t.name, m.role FROM tenant_memberships m"
                    " JOIN tenants t ON t.id = m.tenant_id"
                    " WHERE m.user_id = app_user() AND m.status = 'active' ORDER BY t.name"
                )
            )
        ).all()
    return MeOut(
        user_id=identity.user_id,
        email=identity.email,
        memberships=[MembershipOut(tenant_id=r[0], name=r[1], role=r[2]) for r in rows],
    )


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str


@router.post("/workspaces", response_model=WorkspaceOut, status_code=201)
async def create_workspace(
    body: WorkspaceIn,
    identity: Identity = Depends(get_identity),
    engine: AsyncEngine = Depends(get_engine),
    settings: Settings = Depends(get_settings),
) -> WorkspaceOut:
    async with request_session(engine, user_id=identity.user_id) as s:
        # One at a time per person, so the limit holds.
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('workspaces:' || app_user()::text))")
        )
        # Those they made. Counting every one they administer would let others use up the
        # limit by inviting them.
        created = (await s.execute(text("SELECT atlas_workspaces_created()"))).scalar_one()
        if created >= settings.max_workspaces_per_person:
            raise ProblemError(
                409,
                "workspace_limit",
                "Conflict",
                "You've reached the number of workspaces one person can create.",
            )
        tenant_id = (
            await s.execute(text("SELECT atlas_create_tenant(:n)"), {"n": body.name.strip()})
        ).scalar_one()
    return WorkspaceOut(id=tenant_id, name=body.name.strip())


@router.get("/workspace", response_model=WorkspaceOut)
async def current_workspace(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> WorkspaceOut:
    row = (await db.execute(text("SELECT id, name FROM tenants WHERE id = app_tenant()"))).one()
    return WorkspaceOut(id=row[0], name=row[1])


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    status: str
    kind: str = "person"  # or "service"


def _require_admin(ctx: RequestContext) -> None:
    if not can_manage_workspace(ctx.role):
        raise forbidden("Only workspace admins can do this.")


@router.get("/members", response_model=list[MemberOut])
async def list_members(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[MemberOut]:
    _require_admin(ctx)
    rows = (
        await db.execute(
            text(
                "SELECT u.id, u.email, u.display_name, m.role, m.status, u.kind"
                " FROM tenant_memberships m"
                " JOIN users u ON u.id = m.user_id WHERE m.tenant_id = app_tenant()"
                " ORDER BY u.kind, u.email"
            )
        )
    ).all()
    return [
        MemberOut(user_id=r[0], email=r[1], display_name=r[2], role=r[3], status=r[4], kind=r[5])
        for r in rows
    ]


async def _active_admin_count(db: AsyncSession) -> int:
    return int(
        (
            await db.execute(
                text(
                    "SELECT count(*) FROM tenant_memberships"
                    " WHERE tenant_id = app_tenant() AND role = 'admin' AND status = 'active'"
                )
            )
        ).scalar_one()
    )


async def _require_no_active_documents(db: AsyncSession, user_id: uuid.UUID) -> None:
    owned = (
        await db.execute(
            text(
                "SELECT count(*) FROM documents WHERE owner_id = :u AND status <> 'deleted'"
                " AND source_type <> 'connector'"
            ),
            {"u": user_id},
        )
    ).scalar_one()
    if owned:
        raise ProblemError(
            409,
            "owns_documents",
            "Conflict",
            "This person owns documents. Reassign them first.",
        )


async def _drop_direct_grants(db: AsyncSession, user_id: uuid.UUID) -> None:
    affected = (
        (
            await db.execute(
                text(
                    "DELETE FROM document_acl WHERE tenant_id = app_tenant()"
                    " AND principal_type = 'user' AND principal_id = :u RETURNING document_id"
                ),
                {"u": user_id},
            )
        )
        .scalars()
        .all()
    )
    await notify_index(db, affected, "refresh_acl")


class RoleIn(BaseModel):
    role: RoleName


@router.patch("/members/{user_id}", response_model=MemberOut)
async def change_role(
    user_id: uuid.UUID,
    body: RoleIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> MemberOut:
    _require_admin(ctx)
    current = (
        await db.execute(
            text(
                "SELECT role FROM tenant_memberships"
                " WHERE tenant_id = app_tenant() AND user_id = :u"
            ),
            {"u": user_id},
        )
    ).scalar_one_or_none()
    if current is None:
        raise ProblemError(404, "not_found", "Not found", "The member was not found.")
    kind = (
        await db.execute(text("SELECT kind FROM users WHERE id = :u"), {"u": user_id})
    ).scalar_one()
    if kind == "service":
        raise ProblemError(
            409, "service_account", "Conflict", "A service account's role can't be changed."
        )
    if current == "admin" and body.role != "admin" and await _active_admin_count(db) <= 1:
        raise ProblemError(409, "last_admin", "Conflict", "A workspace needs at least one admin.")
    if body.role in ("employee", "auditor"):
        # Only admins and knowledge managers can own documents.
        await _require_no_active_documents(db, user_id)
    if body.role == "auditor":
        # Auditors cannot hold content access, so existing direct grants would be dead weight.
        await _drop_direct_grants(db, user_id)
        # They lose the page where a shared answer is taken back.
        await db.execute(text("SELECT atlas_forget_reports(:u)"), {"u": user_id})
        await _revoke_keys(db, user_id)
    await db.execute(
        text(
            "UPDATE tenant_memberships SET role = :r"
            " WHERE tenant_id = app_tenant() AND user_id = :u"
        ),
        {"r": body.role, "u": user_id},
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="member.role_change",
        resource_type="user",
        resource_id=str(user_id),
        correlation_id=ctx.request_id,
        detail={"from": current, "to": body.role},
    )
    row = (
        await db.execute(
            text(
                "SELECT u.id, u.email, u.display_name, m.role, m.status FROM tenant_memberships m"
                " JOIN users u ON u.id = m.user_id WHERE m.tenant_id = app_tenant() AND u.id = :u"
            ),
            {"u": user_id},
        )
    ).one()
    return MemberOut(user_id=row[0], email=row[1], display_name=row[2], role=row[3], status=row[4])


async def _revoke_keys(db: AsyncSession, user_id: uuid.UUID) -> None:
    """A key outlives the membership otherwise, and would work again after a re-invite."""
    await db.execute(
        text(
            "UPDATE api_keys SET revoked_at = now() WHERE tenant_id = app_tenant()"
            " AND user_id = :u AND revoked_at IS NULL"
        ),
        {"u": user_id},
    )


@router.delete("/members/{user_id}", status_code=204)
async def remove_member(
    user_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    _require_admin(ctx)
    current = (
        await db.execute(
            text(
                "SELECT role FROM tenant_memberships"
                " WHERE tenant_id = app_tenant() AND user_id = :u"
            ),
            {"u": user_id},
        )
    ).scalar_one_or_none()
    if current is None:
        raise ProblemError(404, "not_found", "Not found", "The member was not found.")
    if current == "admin" and await _active_admin_count(db) <= 1:
        raise ProblemError(409, "last_admin", "Conflict", "A workspace needs at least one admin.")
    await _require_no_active_documents(db, user_id)
    # Soft-deleted documents still point at their owner. Hand them to the acting admin so the
    # membership can go, and drop the person's direct grants so a later re-invite starts clean.
    await db.execute(
        text(
            "UPDATE documents SET owner_id = :admin WHERE owner_id = :u"
            " AND tenant_id = app_tenant()"
            " AND (status = 'deleted' OR source_type = 'connector')"
        ),
        {"admin": ctx.user_id, "u": user_id},
    )
    await _drop_direct_grants(db, user_id)
    await db.execute(text("SELECT atlas_forget_reports(:u)"), {"u": user_id})
    await _revoke_keys(db, user_id)
    await db.execute(
        text("DELETE FROM tenant_memberships WHERE tenant_id = app_tenant() AND user_id = :u"),
        {"u": user_id},
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="member.remove",
        resource_type="user",
        resource_id=str(user_id),
        correlation_id=ctx.request_id,
    )


class InviteIn(BaseModel):
    email: Email
    role: RoleName = "employee"


class InviteOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    status: str


@router.post("/invitations", response_model=InviteOut, status_code=201)
async def invite(
    body: InviteIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> InviteOut:
    _require_admin(ctx)
    exists = (
        await db.execute(
            text(
                "SELECT 1 FROM tenant_memberships m JOIN users u ON u.id = m.user_id"
                " WHERE m.tenant_id = app_tenant() AND lower(u.email) = lower(:e)"
            ),
            {"e": body.email},
        )
    ).first()
    if exists:
        raise ProblemError(409, "already_member", "Conflict", "That person is already a member.")
    try:
        async with db.begin_nested():
            row = (
                await db.execute(
                    text(
                        "INSERT INTO invitations (tenant_id, email, role, invited_by)"
                        " VALUES (app_tenant(), :e, :r, :by) RETURNING id, email, role, status"
                    ),
                    {"e": str(body.email), "r": body.role, "by": ctx.user_id},
                )
            ).one()
    except IntegrityError:
        raise ProblemError(
            409, "already_invited", "Conflict", "A pending invitation exists for that email."
        ) from None
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="invitation.create",
        resource_type="invitation",
        resource_id=str(row[0]),
        correlation_id=ctx.request_id,
        detail={"role": body.role},
    )
    return InviteOut(id=row[0], email=row[1], role=row[2], status=row[3])


@router.get("/invitations", response_model=list[InviteOut])
async def list_invitations(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[InviteOut]:
    _require_admin(ctx)
    rows = (
        await db.execute(
            text(
                "SELECT id, email, role, status FROM invitations"
                " WHERE tenant_id = app_tenant() AND status = 'pending' ORDER BY created_at DESC"
            )
        )
    ).all()
    return [InviteOut(id=r[0], email=r[1], role=r[2], status=r[3]) for r in rows]


@router.delete("/invitations/{invitation_id}", status_code=204)
async def revoke_invitation(
    invitation_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    _require_admin(ctx)
    result = await db.execute(
        text(
            "UPDATE invitations SET status = 'revoked'"
            " WHERE id = :i AND tenant_id = app_tenant() AND status = 'pending'"
        ),
        {"i": invitation_id},
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise ProblemError(404, "not_found", "Not found", "The invitation was not found.")
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="invitation.revoke",
        resource_type="invitation",
        resource_id=str(invitation_id),
        correlation_id=ctx.request_id,
    )
