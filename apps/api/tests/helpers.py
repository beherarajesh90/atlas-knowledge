"""Shared scenario builders for API tests."""

import uuid

from conftest import Actor


async def make_workspace(owner: Actor, name: str = "Acme") -> uuid.UUID:
    resp = await owner.call("POST", "/workspaces", json={"name": name})
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


async def add_member(admin: Actor, tenant: uuid.UUID, person: Actor, email: str, role: str) -> None:
    """Invite by email, then have the person log in, which claims the invitation."""
    resp = await admin.call("POST", "/invitations", tenant, json={"email": email, "role": role})
    assert resp.status_code == 201, resp.text
    me = await person.call("GET", "/me")
    assert any(m["tenant_id"] == str(tenant) for m in me.json()["memberships"]), me.text
