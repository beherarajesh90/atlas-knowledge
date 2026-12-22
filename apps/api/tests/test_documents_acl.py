import uuid

import pytest

from helpers import add_member, make_workspace


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    """alice admin, kim knowledge manager, emma employee, finn employee, audrey auditor."""
    alice, kim, emma, finn, audrey = (actor(n) for n in ("alice", "kim", "emma", "finn", "audrey"))
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, finn, "finn@example.test", "employee")
    await add_member(alice, tenant, audrey, "audrey@example.test", "auditor")
    return {
        "tenant": tenant,
        "alice": alice,
        "kim": kim,
        "emma": emma,
        "finn": finn,
        "audrey": audrey,
    }


async def _doc(o, title="HR policy"):  # type: ignore[no-untyped-def]
    resp = await o["kim"].call("POST", "/documents", o["tenant"], json={"title": title})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def test_new_document_is_private_to_its_owner(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    assert (await org["kim"].call("GET", f"/documents/{doc}", t)).status_code == 200
    for name in ("emma", "alice", "audrey"):
        resp = await org[name].call("GET", f"/documents/{doc}", t)
        assert resp.status_code == 404, name
    listing = (await org["emma"].call("GET", "/documents", t)).json()
    assert listing["items"] == []


async def test_admin_has_no_implicit_read_but_sees_metadata(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org, "Salary bands")
    assert (await org["alice"].call("GET", f"/documents/{doc}", t)).status_code == 404
    assert (await org["alice"].call("GET", "/documents", t)).json()["items"] == []
    meta = (await org["alice"].call("GET", "/admin/documents", t)).json()["items"]
    assert [d["title"] for d in meta] == ["Salary bands"]
    # Employees cannot use the metadata listing.
    assert (await org["emma"].call("GET", "/admin/documents", t)).status_code == 403


async def test_direct_grant_then_revoke_takes_effect_immediately(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    emma_id = await org["emma"].user_id()
    put = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={
            "grants": [{"principal_type": "user", "principal_id": emma_id, "permission": "read"}]
        },
    )
    assert put.status_code == 200
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 200
    assert len((await org["emma"].call("GET", "/documents", t)).json()["items"]) == 1
    await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": []})
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 404
    assert (await org["emma"].call("GET", "/documents", t)).json()["items"] == []


async def test_group_grant_follows_group_membership(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    g = (await org["alice"].call("POST", "/groups", t, json={"name": "finance"})).json()["id"]
    emma_id = await org["emma"].user_id()
    await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={"grants": [{"principal_type": "group", "principal_id": g, "permission": "read"}]},
    )
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 404
    await org["alice"].call("PUT", f"/groups/{g}/members/{emma_id}", t)
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 200
    assert (await org["finn"].call("GET", f"/documents/{doc}", t)).status_code == 404
    await org["alice"].call("DELETE", f"/groups/{g}/members/{emma_id}", t)
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 404


async def test_workspace_grant_reaches_everyone_except_auditors(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={"grants": [{"principal_type": "workspace", "permission": "read"}]},
    )
    for name in ("emma", "finn"):
        assert (await org[name].call("GET", f"/documents/{doc}", t)).status_code == 200
    assert (await org["audrey"].call("GET", f"/documents/{doc}", t)).status_code == 404
    assert (await org["audrey"].call("GET", "/documents", t)).json()["items"] == []
    # Admin still reads nothing through role alone, even for workspace-wide documents? Admins are
    # workspace members, so a workspace-wide grant does reach them. That is a grant, not a role.
    assert (await org["alice"].call("GET", f"/documents/{doc}", t)).status_code == 200


async def test_workspace_grant_cannot_confer_manage(org) -> None:  # type: ignore[no-untyped-def]
    doc = await _doc(org)
    resp = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        org["tenant"],
        json={"grants": [{"principal_type": "workspace", "permission": "manage"}]},
    )
    assert resp.status_code == 422


async def test_auditors_cannot_be_granted_content_access(org) -> None:  # type: ignore[no-untyped-def]
    doc = await _doc(org)
    audrey_id = await org["audrey"].user_id()
    resp = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        org["tenant"],
        json={
            "grants": [{"principal_type": "user", "principal_id": audrey_id, "permission": "read"}]
        },
    )
    assert resp.status_code == 422


async def test_reader_cannot_edit_acl_but_manager_can(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    emma_id, finn_id = await org["emma"].user_id(), await org["finn"].user_id()
    await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={
            "grants": [{"principal_type": "user", "principal_id": emma_id, "permission": "read"}]
        },
    )
    attempt = await org["emma"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={
            "grants": [{"principal_type": "user", "principal_id": finn_id, "permission": "read"}]
        },
    )
    assert attempt.status_code == 403  # can read, so existence is already known
    assert (await org["emma"].call("DELETE", f"/documents/{doc}", t)).status_code == 403
    # Promote emma to manage: now she can share it.
    await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={
            "grants": [{"principal_type": "user", "principal_id": emma_id, "permission": "manage"}]
        },
    )
    ok = await org["emma"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={
            "grants": [
                {"principal_type": "user", "principal_id": emma_id, "permission": "manage"},
                {"principal_type": "user", "principal_id": finn_id, "permission": "read"},
            ]
        },
    )
    assert ok.status_code == 200
    assert (await org["finn"].call("GET", f"/documents/{doc}", t)).status_code == 200


async def test_grants_must_name_members_and_groups_of_this_workspace(actor, org) -> None:  # type: ignore[no-untyped-def]
    eve = actor("eve")
    other = await make_workspace(eve, "Other")
    eve_id = await eve.user_id()
    doc = await _doc(org)
    resp = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        org["tenant"],
        json={"grants": [{"principal_type": "user", "principal_id": eve_id, "permission": "read"}]},
    )
    assert resp.status_code == 422
    other_group = (await eve.call("POST", "/groups", other, json={"name": "x"})).json()["id"]
    resp = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        org["tenant"],
        json={
            "grants": [
                {"principal_type": "group", "principal_id": other_group, "permission": "read"}
            ]
        },
    )
    assert resp.status_code == 422


async def test_cross_tenant_document_ids_are_invisible(actor, org) -> None:  # type: ignore[no-untyped-def]
    eve = actor("eve")
    other = await make_workspace(eve, "Other")
    doc = await _doc(org)
    # Eve asks for Acme's document inside her own workspace, and inside Acme's (not a member).
    assert (await eve.call("GET", f"/documents/{doc}", other)).status_code == 404
    assert (await eve.call("GET", f"/documents/{doc}", org["tenant"])).status_code == 404
    assert (await eve.call("DELETE", f"/documents/{doc}", other)).status_code == 404
    assert (await eve.call("GET", f"/documents/{uuid.uuid4()}", other)).status_code == 404


async def test_effective_access_lists_who_can_read_and_why(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    g = (await org["alice"].call("POST", "/groups", t, json={"name": "ops"})).json()["id"]
    emma_id, finn_id = await org["emma"].user_id(), await org["finn"].user_id()
    await org["alice"].call("PUT", f"/groups/{g}/members/{finn_id}", t)
    await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        t,
        json={
            "grants": [
                {"principal_type": "user", "principal_id": emma_id, "permission": "read"},
                {"principal_type": "group", "principal_id": g, "permission": "read"},
            ]
        },
    )
    readers = (await org["kim"].call("GET", f"/documents/{doc}/effective-access", t)).json()
    by_email = {r["email"]: r["via"] for r in readers}
    assert by_email == {
        "kim@example.test": ["owner"],
        "emma@example.test": ["direct"],
        "finn@example.test": ["group"],
    }
    assert (
        await org["emma"].call("GET", f"/documents/{doc}/effective-access", t)
    ).status_code == 403


async def test_admin_manages_access_by_role_without_reading_content(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    alice, emma = org["alice"], org["emma"]
    emma_id = await emma.user_id()
    assert (await alice.call("GET", f"/documents/{doc}", t)).status_code == 404
    assert (await alice.call("GET", f"/documents/{doc}/acl", t)).status_code == 200
    assert (await alice.call("GET", f"/documents/{doc}/effective-access", t)).status_code == 200
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    put = await alice.call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant]})
    assert put.status_code == 200
    assert (await emma.call("GET", f"/documents/{doc}", t)).status_code == 200
    # Still no read for the admin until they grant it to themselves, and that is logged.
    assert (await alice.call("GET", f"/documents/{doc}", t)).status_code == 404
    alice_id = await alice.user_id()
    me = {"principal_type": "user", "principal_id": alice_id, "permission": "read"}
    await alice.call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant, me]})
    assert (await alice.call("GET", f"/documents/{doc}", t)).status_code == 200
    events = (await alice.call("GET", "/admin/audit-events?action=document.acl_change", t)).json()
    latest = events["items"][0]
    assert latest["actor_email"] == "alice@example.test"
    added = latest["detail"]["added"]
    assert [g["principal_id"] for g in added] == [alice_id]
    assert (await alice.call("DELETE", f"/documents/{doc}", t)).status_code == 204


async def test_auditor_can_view_access_but_not_change_it(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    audrey = org["audrey"]
    assert (await audrey.call("GET", f"/documents/{doc}", t)).status_code == 404
    assert (await audrey.call("GET", f"/documents/{doc}/effective-access", t)).status_code == 200
    assert (await audrey.call("GET", f"/documents/{doc}/acl", t)).status_code == 200
    assert (
        await audrey.call("PUT", f"/documents/{doc}/acl", t, json={"grants": []})
    ).status_code == 404
    assert (await audrey.call("DELETE", f"/documents/{doc}", t)).status_code == 404


async def test_only_owner_or_admin_can_change_workspace_wide_sharing(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    emma_id = await org["emma"].user_id()
    manage = {"principal_type": "user", "principal_id": emma_id, "permission": "manage"}
    ws = {"principal_type": "workspace", "principal_id": None, "permission": "read"}
    assert (
        await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [manage]})
    ).status_code == 200
    # Emma holds a manage grant, which is enough for people but not for the whole workspace.
    resp = await org["emma"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [manage, ws]})
    assert resp.status_code == 403
    assert (
        await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [manage, ws]})
    ).status_code == 200
    assert (
        await org["emma"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [manage]})
    ).status_code == 403


async def test_admin_can_reassign_ownership_and_it_is_audited(actor, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    gus = actor("gus")
    await add_member(org["alice"], t, gus, "gus@example.test", "knowledge_manager")
    alice_id, emma_id = await org["alice"].user_id(), await org["emma"].user_id()
    gus_id = await gus.user_id()
    bad = await org["alice"].call("POST", f"/documents/{doc}/owner", t, json={"user_id": emma_id})
    assert bad.status_code == 422  # employees cannot own documents
    selfish = await org["alice"].call(
        "POST", f"/documents/{doc}/owner", t, json={"user_id": alice_id}
    )
    assert selfish.status_code == 422  # reassigning to yourself would be a back door to content
    ok = await org["alice"].call("POST", f"/documents/{doc}/owner", t, json={"user_id": gus_id})
    assert ok.status_code == 200 and ok.json()["owner_id"] == gus_id
    assert (
        await org["kim"].call("GET", f"/documents/{doc}", t)
    ).status_code == 404  # custody moved
    events = (
        await org["alice"].call("GET", "/admin/audit-events?action=document.owner_reassign", t)
    ).json()
    assert len(events["items"]) == 1
    assert (
        await org["emma"].call("POST", f"/documents/{doc}/owner", t, json={"user_id": gus_id})
    ).status_code == 403


async def test_denied_access_is_audited(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 404
    events = (await org["alice"].call("GET", "/admin/audit-events?action=access.denied", t)).json()
    assert len(events["items"]) == 1
    assert events["items"][0]["actor_email"] == "emma@example.test"
    assert events["items"][0]["resource_id"] == doc


async def test_only_admins_and_knowledge_managers_create_documents(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    for name, status in (("emma", 403), ("audrey", 403), ("kim", 201), ("alice", 201)):
        resp = await org[name].call("POST", "/documents", t, json={"title": "x"})
        assert resp.status_code == status, name


async def test_document_pagination_is_stable_and_complete(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    created = {await _doc(org, f"doc {i}") for i in range(5)}
    seen: list[str] = []
    cursor = None
    while True:
        url = "/documents?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = (await org["kim"].call("GET", url, t)).json()
        seen += [d["id"] for d in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 5 and set(seen) == created
    assert (await org["kim"].call("GET", "/documents?cursor=%%%", t)).status_code == 400


async def test_deleted_document_disappears_and_is_audited(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await _doc(org)
    assert (await org["kim"].call("DELETE", f"/documents/{doc}", t)).status_code == 204
    assert (await org["kim"].call("GET", f"/documents/{doc}", t)).status_code == 404
    events = (
        await org["alice"].call("GET", "/admin/audit-events?action=document.delete", t)
    ).json()
    assert len(events["items"]) == 1


async def test_directory_is_for_sharers_and_hides_auditors(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    resp = await org["kim"].call("GET", "/directory", t)
    assert resp.status_code == 200
    emails = {p["email"] for p in resp.json()["people"]}
    assert "audrey@example.test" not in emails and "emma@example.test" in emails
    assert (await org["emma"].call("GET", "/directory", t)).status_code == 403


async def test_document_shows_owner_email(org) -> None:  # type: ignore[no-untyped-def]
    doc = await org["kim"].call("POST", "/documents", org["tenant"], json={"title": "x"})
    assert doc.json()["owner_email"] == "kim@example.test"
