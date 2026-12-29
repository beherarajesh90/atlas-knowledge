import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz.policy import can_list_groups, can_manage_workspace
from atlas.config import Settings, get_settings
from atlas.errors import ProblemError, forbidden
from atlas.ingestion.outbox import notify_index

router = APIRouter(prefix="/groups", tags=["groups"])


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class GroupOut(BaseModel):
    id: uuid.UUID
    name: str
    member_count: int = 0
    # Set when the members come from the identity provider's group of this name.
    external_name: str | None = None


class LinkIn(BaseModel):
    # Required, so that a misspelt field is refused and not read as "unlink".
    model_config = ConfigDict(extra="forbid")

    external_name: str | None = Field(max_length=200)


def _require_admin(ctx: RequestContext) -> None:
    if not can_manage_workspace(ctx.role):
        raise forbidden("Only workspace admins can do this.")


async def _group_exists(db: AsyncSession, group_id: uuid.UUID) -> None:
    found = (
        await db.execute(
            text("SELECT 1 FROM groups WHERE id = :g AND tenant_id = app_tenant()"), {"g": group_id}
        )
    ).first()
    if found is None:
        raise ProblemError(404, "not_found", "Not found", "The group was not found.")


@router.post("", response_model=GroupOut, status_code=201)
async def create_group(
    body: GroupIn, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> GroupOut:
    _require_admin(ctx)
    try:
        async with db.begin_nested():
            row = (
                await db.execute(
                    text(
                        "INSERT INTO groups (tenant_id, name) VALUES (app_tenant(), :n)"
                        " RETURNING id, name"
                    ),
                    {"n": body.name.strip()},
                )
            ).one()
    except IntegrityError:
        raise ProblemError(
            409, "group_exists", "Conflict", "A group with that name exists."
        ) from None
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="group.create",
        resource_type="group",
        resource_id=str(row[0]),
        correlation_id=ctx.request_id,
    )
    return GroupOut(id=row[0], name=row[1])


@router.get("", response_model=list[GroupOut])
async def list_groups(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[GroupOut]:
    if not can_list_groups(ctx.role):
        raise forbidden()
    rows = (
        await db.execute(
            text(
                "SELECT g.id, g.name, count(gm.user_id), g.external_name FROM groups g"
                " LEFT JOIN group_memberships gm ON gm.group_id = g.id"
                " WHERE g.tenant_id = app_tenant() GROUP BY g.id, g.name ORDER BY g.name"
            )
        )
    ).all()
    return [GroupOut(id=r[0], name=r[1], member_count=r[2], external_name=r[3]) for r in rows]


async def _revoke_stopped_keys(db: AsyncSession, ctx: RequestContext, group_id: uuid.UUID) -> None:
    """A key stopped because its owner hasn't signed in lately must not start again just because
    a group stops following the provider. Call before the group or its link is changed."""
    revoked = await db.execute(
        text(
            "UPDATE api_keys k SET revoked_at = now() FROM users u"
            " WHERE u.id = k.user_id AND u.kind = 'person' AND k.tenant_id = app_tenant()"
            " AND k.revoked_at IS NULL AND (u.groups_token_at IS NULL"
            " OR u.groups_token_at <= now() - interval '24 hours')"
            " AND EXISTS (SELECT 1 FROM group_memberships gm JOIN groups g ON g.id = gm.group_id"
            " WHERE g.id = :g AND g.external_name IS NOT NULL AND gm.user_id = k.user_id)"
            " RETURNING k.id"
        ),
        {"g": group_id},
    )
    for key_id in revoked.scalars().all():
        await audit_in(
            db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.user_id,
            action="api_key.revoke",
            resource_type="api_key",
            resource_id=str(key_id),
            correlation_id=ctx.request_id,
        )


@router.delete("/{group_id}", status_code=204)
async def delete_group(
    group_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    _require_admin(ctx)
    await _group_exists(db, group_id)
    await _revoke_stopped_keys(db, ctx, group_id)
    # ACL rows that name the group would silently dangle, so remove them with it.
    affected = (
        (
            await db.execute(
                text(
                    "DELETE FROM document_acl WHERE principal_type = 'group' AND principal_id = :g"
                    " AND tenant_id = app_tenant() RETURNING document_id"
                ),
                {"g": group_id},
            )
        )
        .scalars()
        .all()
    )
    await notify_index(db, affected, "refresh_acl")
    await db.execute(text("DELETE FROM groups WHERE id = :g"), {"g": group_id})
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="group.delete",
        resource_type="group",
        resource_id=str(group_id),
        correlation_id=ctx.request_id,
    )


@router.put("/{group_id}/link", response_model=GroupOut)
async def link_group(
    group_id: uuid.UUID,
    body: LinkIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    settings: Settings = Depends(get_settings),
) -> GroupOut:
    """Take the members from a group at the identity provider, or stop doing so.

    Both empty the group, so that nobody keeps access the provider didn't give or has since taken
    away. Linked people come back as their next tokens arrive; an unlinked group is filled by hand
    again."""
    _require_admin(ctx)
    await _group_exists(db, group_id)
    name = (body.external_name or "").strip().removeprefix("/") or None
    allowed = settings.group_link_workspaces
    if name is not None and allowed and ctx.tenant_id not in allowed:
        raise ProblemError(
            403,
            "linking_not_allowed",
            "Forbidden",
            "The server's operator hasn't let this workspace use the sign-in provider's groups.",
        )
    before = (
        await db.execute(
            text("SELECT external_name FROM groups WHERE id = :g FOR NO KEY UPDATE"),
            {"g": group_id},
        )
    ).scalar_one()
    removed: list[uuid.UUID] = []
    if name != before:
        await _revoke_stopped_keys(db, ctx, group_id)
        try:
            async with db.begin_nested():
                await db.execute(
                    text("UPDATE groups SET external_name = :n WHERE id = :g"),
                    {"n": name, "g": group_id},
                )
        except IntegrityError:
            raise ProblemError(
                409,
                "already_linked",
                "Conflict",
                "Another group is already linked to that name.",
            ) from None
        gone = await db.execute(
            text("DELETE FROM group_memberships WHERE group_id = :g RETURNING user_id"),
            {"g": group_id},
        )
        removed = list(gone.scalars())
        await audit_in(
            db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.user_id,
            action="group.link" if name else "group.unlink",
            resource_type="group",
            resource_id=str(group_id),
            correlation_id=ctx.request_id,
            detail={"external_name": name or before, "removed": len(removed)},
        )
    row = (
        await db.execute(
            text(
                "SELECT g.id, g.name, (SELECT count(*) FROM group_memberships gm"
                " WHERE gm.group_id = g.id), g.external_name FROM groups g WHERE g.id = :g"
            ),
            {"g": group_id},
        )
    ).one()
    return GroupOut(id=row[0], name=row[1], member_count=row[2], external_name=row[3])


async def _require_hand_edited(db: AsyncSession, group_id: uuid.UUID) -> None:
    linked = (
        await db.execute(
            text(
                "SELECT external_name FROM groups WHERE id = :g AND tenant_id = app_tenant()"
                " FOR SHARE"
            ),
            {"g": group_id},
        )
    ).first()
    if linked is None:
        raise ProblemError(404, "not_found", "Not found", "The group was not found.")
    if linked[0] is not None:
        raise ProblemError(
            409,
            "linked_group",
            "Conflict",
            "This group's members come from your sign-in provider. Change them there.",
        )


@router.put("/{group_id}/members/{user_id}", status_code=204)
async def add_member(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    _require_admin(ctx)
    await _require_hand_edited(db, group_id)
    member = (
        await db.execute(
            text(
                "SELECT u.kind FROM tenant_memberships m JOIN users u ON u.id = m.user_id"
                " WHERE m.tenant_id = app_tenant() AND m.user_id = :u"
            ),
            {"u": user_id},
        )
    ).first()
    if member is None:
        raise ProblemError(404, "not_found", "Not found", "The member was not found.")
    if member[0] == "service":
        raise ProblemError(
            409,
            "service_account",
            "Conflict",
            "A service account can't be in a group. Share documents with it directly.",
        )
    await db.execute(
        text(
            "INSERT INTO group_memberships (tenant_id, group_id, user_id)"
            " VALUES (app_tenant(), :g, :u) ON CONFLICT DO NOTHING"
        ),
        {"g": group_id, "u": user_id},
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="group.member_add",
        resource_type="group",
        resource_id=str(group_id),
        correlation_id=ctx.request_id,
        detail={"user_id": str(user_id)},
    )


@router.delete("/{group_id}/members/{user_id}", status_code=204)
async def remove_member(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> None:
    _require_admin(ctx)
    await _require_hand_edited(db, group_id)
    await db.execute(
        text(
            "DELETE FROM group_memberships WHERE group_id = :g AND user_id = :u"
            " AND tenant_id = app_tenant()"
        ),
        {"g": group_id, "u": user_id},
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="group.member_remove",
        resource_type="group",
        resource_id=str(group_id),
        correlation_id=ctx.request_id,
        detail={"user_id": str(user_id)},
    )


class GroupMemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str


@router.get("/{group_id}/members", response_model=list[GroupMemberOut])
async def list_group_members(
    group_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> list[GroupMemberOut]:
    if not can_list_groups(ctx.role):
        raise forbidden()
    await _group_exists(db, group_id)
    rows = (
        await db.execute(
            text(
                "SELECT u.id, u.email, u.display_name FROM group_memberships gm"
                " JOIN users u ON u.id = gm.user_id WHERE gm.group_id = :g ORDER BY u.email"
            ),
            {"g": group_id},
        )
    ).all()
    return [GroupMemberOut(user_id=r[0], email=r[1], display_name=r[2]) for r in rows]
