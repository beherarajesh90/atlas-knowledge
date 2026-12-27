"""Whether the caller still belongs to the workspace, asked again in the middle of long work.

The role in the request context was read when the request began. Writing an answer can take
minutes, and someone removed or made an auditor meanwhile must not receive it.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.authz.policy import can_read_content_by_role


async def may_read_content(db: AsyncSession) -> bool:
    role = (
        await db.execute(
            text(
                "SELECT role FROM tenant_memberships WHERE tenant_id = app_tenant()"
                " AND user_id = app_user() AND status = 'active'"
            )
        )
    ).scalar_one_or_none()
    return role is not None and can_read_content_by_role(role)
