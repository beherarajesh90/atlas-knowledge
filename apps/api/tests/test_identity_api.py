import uuid

from helpers import add_member, make_workspace


async def test_unauthenticated_request_is_rejected(client) -> None:  # type: ignore[no-untyped-def]
    resp = await client.get("/api/v1/me")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == "unauthorized"
    assert resp.json()["request_id"]


async def test_garbage_and_wrong_audience_tokens_are_rejected(client, actor) -> None:  # type: ignore[no-untyped-def]
    bad = await client.get("/api/v1/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert bad.status_code == 401
    wrong_aud = actor("mallory", audience="someone-else")
    assert (await wrong_aud.call("GET", "/me")).status_code == 401


async def test_first_login_creates_user_and_workspace_makes_admin(actor) -> None:  # type: ignore[no-untyped-def]
    alice = actor("alice")
    me = (await alice.call("GET", "/me")).json()
    assert me["memberships"] == []
    tenant = await make_workspace(alice, "Acme")
    me = (await alice.call("GET", "/me")).json()
    assert [(m["name"], m["role"]) for m in me["memberships"]] == [("Acme", "admin")]
    ws = await alice.call("GET", "/workspace", tenant)
    assert ws.json()["name"] == "Acme"


async def test_tenant_header_is_required_and_membership_checked(actor) -> None:  # type: ignore[no-untyped-def]
    alice, mallory = actor("alice"), actor("mallory")
    tenant = await make_workspace(alice)
    assert (await alice.call("GET", "/members")).status_code == 400
    # A non-member and a nonexistent workspace are indistinguishable.
    stranger = await mallory.call("GET", "/members", tenant)
    ghost = await mallory.call("GET", "/members", uuid.uuid4())
    assert stranger.status_code == ghost.status_code == 404
    assert stranger.json()["detail"] == ghost.json()["detail"]
    assert (await mallory.call("GET", "/members", "not-a-uuid")).status_code == 400


async def test_invitation_attaches_to_verified_email_only(actor) -> None:  # type: ignore[no-untyped-def]
    alice = actor("alice")
    tenant = await make_workspace(alice)
    inv = await alice.call(
        "POST", "/invitations", tenant, json={"email": "bob@example.test", "role": "employee"}
    )
    assert inv.status_code == 201

    unverified_bob = actor("bob", verified=False)
    assert (await unverified_bob.call("GET", "/me")).json()["memberships"] == []

    wrong_person = actor("carol")
    assert (await wrong_person.call("GET", "/me")).json()["memberships"] == []

    verified_bob = actor("bob", verified=True)
    me = (await verified_bob.call("GET", "/me")).json()
    assert [m["role"] for m in me["memberships"]] == ["employee"]
    # Claimed invitations cannot be claimed again by someone else with the same email.
    assert (await alice.call("GET", "/invitations", tenant)).json() == []


async def test_duplicate_invite_and_existing_member_conflict(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob = actor("alice"), actor("bob")
    tenant = await make_workspace(alice)
    body = {"email": "bob@example.test", "role": "employee"}
    assert (await alice.call("POST", "/invitations", tenant, json=body)).status_code == 201
    assert (await alice.call("POST", "/invitations", tenant, json=body)).status_code == 409
    await bob.call("GET", "/me")
    resp = await alice.call("POST", "/invitations", tenant, json=body)
    assert resp.status_code == 409 and resp.json()["code"] == "already_member"


async def test_only_admins_manage_members(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob = actor("alice"), actor("bob")
    tenant = await make_workspace(alice)
    await add_member(alice, tenant, bob, "bob@example.test", "knowledge_manager")
    assert (await bob.call("GET", "/members", tenant)).status_code == 403
    assert (
        await bob.call("POST", "/invitations", tenant, json={"email": "x@example.test"})
    ).status_code == 403
    assert (await bob.call("POST", "/groups", tenant, json={"name": "g"})).status_code == 403
    members = (await alice.call("GET", "/members", tenant)).json()
    assert {m["email"] for m in members} == {"alice@example.test", "bob@example.test"}


async def test_last_admin_cannot_be_demoted_or_removed(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob = actor("alice"), actor("bob")
    tenant = await make_workspace(alice)
    alice_id = await alice.user_id()
    demote = await alice.call("PATCH", f"/members/{alice_id}", tenant, json={"role": "employee"})
    assert demote.status_code == 409 and demote.json()["code"] == "last_admin"
    assert (await alice.call("DELETE", f"/members/{alice_id}", tenant)).status_code == 409
    await add_member(alice, tenant, bob, "bob@example.test", "admin")
    assert (
        await alice.call("PATCH", f"/members/{alice_id}", tenant, json={"role": "employee"})
    ).status_code == 200


async def test_member_with_documents_cannot_be_removed_until_reassigned(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob = actor("alice"), actor("bob")
    tenant = await make_workspace(alice)
    await add_member(alice, tenant, bob, "bob@example.test", "knowledge_manager")
    doc = (await bob.call("POST", "/documents", tenant, json={"title": "Plan"})).json()
    bob_id = await bob.user_id()
    resp = await alice.call("DELETE", f"/members/{bob_id}", tenant)
    assert resp.status_code == 409 and resp.json()["code"] == "owns_documents"
    carol = actor("carol")
    await add_member(alice, tenant, carol, "carol@example.test", "knowledge_manager")
    carol_id = await carol.user_id()
    assert (
        await alice.call(
            "POST", f"/documents/{doc['id']}/owner", tenant, json={"user_id": carol_id}
        )
    ).status_code == 200
    assert (await alice.call("DELETE", f"/members/{bob_id}", tenant)).status_code == 204
    assert (await bob.call("GET", "/members", tenant)).status_code == 404  # no longer a member


async def test_removing_a_member_clears_deleted_documents_and_direct_grants(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob, emma = actor("alice"), actor("bob"), actor("emma")
    tenant = await make_workspace(alice)
    await add_member(alice, tenant, bob, "bob@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    emma_id, bob_id = await emma.user_id(), await bob.user_id()
    gone = (await bob.call("POST", "/documents", tenant, json={"title": "Old"})).json()["id"]
    kept = (await bob.call("POST", "/documents", tenant, json={"title": "Live"})).json()["id"]
    await bob.call("DELETE", f"/documents/{gone}", tenant)
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await bob.call("PUT", f"/documents/{kept}/acl", tenant, json={"grants": [grant]})
    # Bob still owns a live document, so removal waits; deleting it clears the way even though
    # the soft-deleted row still names him as owner.
    assert (await alice.call("DELETE", f"/members/{bob_id}", tenant)).status_code == 409
    await bob.call("DELETE", f"/documents/{kept}", tenant)
    assert (await alice.call("DELETE", f"/members/{bob_id}", tenant)).status_code == 204
    # Removing Emma drops her direct grants, so re-adding her does not bring access back.
    carol = actor("carol")
    await add_member(alice, tenant, carol, "carol@example.test", "knowledge_manager")
    doc = (await carol.call("POST", "/documents", tenant, json={"title": "Plan"})).json()["id"]
    await carol.call("PUT", f"/documents/{doc}/acl", tenant, json={"grants": [grant]})
    assert (await emma.call("GET", f"/documents/{doc}", tenant)).status_code == 200
    assert (await alice.call("DELETE", f"/members/{emma_id}", tenant)).status_code == 204
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    assert (await emma.call("GET", f"/documents/{doc}", tenant)).status_code == 404
    # The stale grant no longer breaks saving the document's sharing either.
    assert (
        await carol.call("PUT", f"/documents/{doc}/acl", tenant, json={"grants": []})
    ).status_code == 200


async def test_changing_a_member_to_auditor_drops_their_direct_grants(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob, emma = actor("alice"), actor("bob"), actor("emma")
    tenant = await make_workspace(alice)
    await add_member(alice, tenant, bob, "bob@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    emma_id = await emma.user_id()
    doc = (await bob.call("POST", "/documents", tenant, json={"title": "Plan"})).json()["id"]
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await bob.call("PUT", f"/documents/{doc}/acl", tenant, json={"grants": [grant]})
    resp = await alice.call("PATCH", f"/members/{emma_id}", tenant, json={"role": "auditor"})
    assert resp.status_code == 200, resp.text
    assert (
        await bob.call("PUT", f"/documents/{doc}/acl", tenant, json={"grants": []})
    ).status_code == 200


async def test_groups_lifecycle_and_tenant_scoping(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob, eve = actor("alice"), actor("bob"), actor("eve")
    tenant = await make_workspace(alice, "A")
    other = await make_workspace(eve, "B")
    await add_member(alice, tenant, bob, "bob@example.test", "employee")
    g = (await alice.call("POST", "/groups", tenant, json={"name": "finance"})).json()
    assert (
        await alice.call("POST", "/groups", tenant, json={"name": "finance"})
    ).status_code == 409
    bob_id = await bob.user_id()
    assert (
        await alice.call("PUT", f"/groups/{g['id']}/members/{bob_id}", tenant)
    ).status_code == 204
    members = (await alice.call("GET", f"/groups/{g['id']}/members", tenant)).json()
    assert [m["email"] for m in members] == ["bob@example.test"]
    # Another tenant's admin cannot see or touch this group, and gets a plain 404.
    assert (await eve.call("GET", f"/groups/{g['id']}/members", other)).status_code == 404
    assert (await eve.call("DELETE", f"/groups/{g['id']}", other)).status_code == 404
    # Eve cannot add Alice's member to her own group either.
    eve_group = (await eve.call("POST", "/groups", other, json={"name": "x"})).json()
    r = await eve.call("PUT", f"/groups/{eve_group['id']}/members/{bob_id}", other)
    assert r.status_code == 404


async def test_audit_log_records_privileged_actions_and_is_role_gated(actor) -> None:  # type: ignore[no-untyped-def]
    alice, bob, auditor = actor("alice"), actor("bob"), actor("audrey")
    tenant = await make_workspace(alice)
    await add_member(alice, tenant, bob, "bob@example.test", "employee")
    await add_member(alice, tenant, auditor, "audrey@example.test", "auditor")
    await alice.call("POST", "/groups", tenant, json={"name": "g"})
    assert (await bob.call("GET", "/admin/audit-events", tenant)).status_code == 403
    for who in (alice, auditor):
        resp = await who.call("GET", "/admin/audit-events", tenant)
        assert resp.status_code == 200
        actions = [e["action"] for e in resp.json()["items"]]
        assert {
            "workspace.create",
            "invitation.create",
            "invitation.accept",
            "group.create",
        } <= set(actions)
    first = (await alice.call("GET", "/admin/audit-events?limit=2", tenant)).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    nxt = (
        await alice.call(
            "GET", f"/admin/audit-events?limit=2&cursor={first['next_cursor']}", tenant
        )
    ).json()
    assert {e["id"] for e in first["items"]}.isdisjoint({e["id"] for e in nxt["items"]})


async def test_invalid_input_is_a_problem_response(actor) -> None:  # type: ignore[no-untyped-def]
    alice = actor("alice")
    resp = await alice.call("POST", "/workspaces", json={"name": ""})
    assert resp.status_code == 422 and resp.json()["code"] == "validation_error"
