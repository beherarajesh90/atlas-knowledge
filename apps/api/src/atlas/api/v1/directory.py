import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz.policy import can_list_groups, can_read_content_by_role
from atlas.errors import forbidden

router = APIRouter(prefix="/directory", tags=["directory"])


class PersonOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    kind: str = "person"  # or "service"


class DirectoryGroupOut(BaseModel):
    id: uuid.UUID
    name: str


class DirectoryOut(BaseModel):
    people: list[PersonOut]
    groups: list[DirectoryGroupOut]


@router.get("", response_model=DirectoryOut)
async def directory(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> DirectoryOut:
    """Who and what can be named in a sharing dialog. Excludes auditors: they cannot hold access."""
    if not can_list_groups(ctx.role):
        raise forbidden()
    people = (
        await db.execute(
            text(
                "SELECT u.id, u.email, u.display_name, m.role, u.kind FROM tenant_memberships m"
                " JOIN users u ON u.id = m.user_id"
                " WHERE m.tenant_id = app_tenant() AND m.status = 'active' ORDER BY u.email"
            )
        )
    ).all()
    groups = (
        await db.execute(
            text("SELECT id, name FROM groups WHERE tenant_id = app_tenant() ORDER BY name")
        )
    ).all()
    return DirectoryOut(
        people=[
            PersonOut(user_id=r[0], email=r[1], display_name=r[2], role=r[3], kind=r[4])
            for r in people
            if can_read_content_by_role(r[3])
        ],
        groups=[DirectoryGroupOut(id=r[0], name=r[1]) for r in groups],
    )
