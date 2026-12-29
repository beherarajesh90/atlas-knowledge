"""Groups that follow the identity provider, service accounts, and the workspace limit."""

# ruff: noqa: F811

import uuid

import psycopg
import pytest

from atlas.auth.tokens import _groups
from atlas.config import get_settings
from helpers import add_member, make_workspace
from test_answers import doc_ready, org, relay_outbox  # noqa: F401  (org is a fixture)
from test_api_keys_mcp import SECRET, allow, make_key, rpc, tool


def sql(dsn, statement, *args):  # type: ignore[no-untyped-def]
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.execute(statement, args)
        return cur.fetchall() if cur.description else []


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, None),  # says nothing
        ({"groups_listed": True}, ()),  # in none
        ({"groups_listed": "true"}, None),
        ({"groups": []}, ()),
        ({"groups": ["/finance", "hr", 7]}, ("finance", "hr")),
        ({"groups": "finance"}, ("finance",)),
        ({"groups": {}}, None),
        ({"groups": {}, "groups_listed": True}, ()),
        ({"_claim_names": {"groups": "src1"}}, None),  # too many to list
    ],
)
def test_reading_the_groups_claim(payload, expected) -> None:  # type: ignore[no-untyped-def]
    assert _groups(payload) == expected


async def group(o, name: str, link: str | None = None) -> str:
    made = await o["alice"].call("POST", "/groups", o["tenant"], json={"name": name})
    assert made.status_code == 201, made.text
    if link is not None:
        r = await o["alice"].call(
            "PUT", f"/groups/{made.json()['id']}/link", o["tenant"], json={"external_name": link}
        )
        assert r.status_code == 200, r.text
    return str(made.json()["id"])


async def members(o, group_id: str) -> list[str]:
    r = await o["alice"].call("GET", f"/groups/{group_id}/members", o["tenant"])
    return sorted(m["email"].split("@")[0] for m in r.json())


async def test_a_linked_group_follows_the_newest_token(org, actor) -> None:  # type: ignore[no-untyped-def]
    finance = await group(org, "Finance", "/finance")
    by_hand = await group(org, "Book club")
    emma_id = await org["emma"].user_id()
    put = f"/groups/{by_hand}/members/{emma_id}"
    assert (await org["alice"].call("PUT", put, org["tenant"])).status_code == 204

    await actor("emma", groups=["finance"], issued_ago=100).call("GET", "/me")
    assert await members(org, finance) == ["emma"]
    # A token that doesn't mention groups changes nothing.
    await actor("emma", issued_ago=90).call("GET", "/me")
    assert await members(org, finance) == ["emma"]
    # In no groups any more: only the linked group is cleared.
    await actor("emma", listed=True, issued_ago=50).call("GET", "/me")
    assert await members(org, finance) == [] and await members(org, by_hand) == ["emma"]
    # An older token that still lists the group can't bring it back.
    await actor("emma", groups=["finance"], issued_ago=80).call("GET", "/me")
    assert await members(org, finance) == []
    events = (await org["alice"].call("GET", "/admin/audit-events", org["tenant"])).json()
    actions = [e["action"] for e in events["items"]]
    assert "group.sync_add" in actions and "group.sync_remove" in actions


async def test_linking_empties_a_group_and_stops_hand_edits(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    team = await group(org, "Team")
    emma_id = await org["emma"].user_id()
    put = f"/groups/{team}/members/{emma_id}"
    assert (await org["alice"].call("PUT", put, t)).status_code == 204
    linked = await org["alice"].call(
        "PUT", f"/groups/{team}/link", t, json={"external_name": "team"}
    )
    assert linked.json()["external_name"] == "team" and linked.json()["member_count"] == 0
    for method in ("PUT", "DELETE"):
        r = await org["alice"].call(method, put, t)
        assert r.status_code == 409 and r.json()["code"] == "linked_group"
    other = await group(org, "Other")
    r = await org["alice"].call("PUT", f"/groups/{other}/link", t, json={"external_name": "team"})
    assert r.status_code == 409 and r.json()["code"] == "already_linked"
    r = await org["kim"].call("PUT", f"/groups/{team}/link", t, json={"external_name": None})
    assert r.status_code == 403
    for wrong in ({}, {"externalName": "team"}):  # must not read as "unlink"
        assert (
            await org["alice"].call("PUT", f"/groups/{team}/link", t, json=wrong)
        ).status_code == 422
    free = await org["alice"].call("PUT", f"/groups/{team}/link", t, json={"external_name": ""})
    assert free.json()["external_name"] is None
    assert (await org["alice"].call("PUT", put, t)).status_code == 204


@pytest.mark.parametrize("how", ["unlink", "delete"])
async def test_a_stopped_key_stays_stopped(  # type: ignore[no-untyped-def]
    client, org, actor, db_admin_dsn, how
) -> None:
    await allow(org)
    finance = await group(org, "Finance", "finance")
    fresh = actor("emma", groups=["finance"])
    key = (await make_key({"emma": fresh, "tenant": org["tenant"]}))["key"]
    sql(db_admin_dsn, "UPDATE users SET groups_token_at = now() - interval '25 hours'")
    if how == "unlink":
        r = await org["alice"].call(
            "PUT", f"/groups/{finance}/link", org["tenant"], json={"external_name": None}
        )
        assert r.status_code == 200 and r.json()["member_count"] == 0
        assert await members(org, finance) == []
    else:
        r = await org["alice"].call("DELETE", f"/groups/{finance}", org["tenant"])
        assert r.status_code == 204
    assert (await rpc(client, key, "tools/list")).status_code == 401


async def test_the_operator_can_limit_who_links(org, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    team = await group(org, "Team")
    path = f"/groups/{team}/link"
    monkeypatch.setattr(get_settings(), "group_link_workspaces", [uuid.uuid4()])
    r = await org["alice"].call("PUT", path, org["tenant"], json={"external_name": "team"})
    assert r.status_code == 403 and r.json()["code"] == "linking_not_allowed"
    monkeypatch.setattr(get_settings(), "group_link_workspaces", [org["tenant"]])
    r = await org["alice"].call("PUT", path, org["tenant"], json={"external_name": "team"})
    assert r.status_code == 200


async def test_sync_reaches_every_workspace_of_the_person_and_no_other(org, actor) -> None:  # type: ignore[no-untyped-def]
    here = await group(org, "Finance", "finance")
    bob = actor("bob")
    elsewhere = {"alice": bob, "tenant": await make_workspace(bob, "Elsewhere")}
    there = await group(elsewhere, "Finance", "finance")
    await actor("emma", groups=["finance"]).call("GET", "/me")
    assert await members(org, here) == ["emma"]
    assert await members(elsewhere, there) == []  # emma isn't in that workspace


async def test_access_follows_the_group(engine, runtime, org, actor) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    finance = await group(org, "Finance", "finance")
    doc = (await doc_ready(engine, runtime, org))["document_id"]
    grant = {"principal_type": "group", "principal_id": finance, "permission": "read"}
    r = await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant]})
    assert r.status_code in (200, 201, 204), r.text
    assert (await org["emma"].call("GET", f"/documents/{doc}", t)).status_code == 404
    inside = actor("emma", groups=["finance"], issued_ago=60)
    assert (await inside.call("GET", f"/documents/{doc}", t)).status_code == 200
    outside = actor("emma", groups=["hr"], issued_ago=30)
    assert (await outside.call("GET", f"/documents/{doc}", t)).status_code == 404
    assert (await inside.call("GET", f"/documents/{doc}", t)).status_code == 404


async def test_a_key_stops_when_provider_groups_go_stale(  # type: ignore[no-untyped-def]
    client, org, actor, db_admin_dsn
) -> None:
    await allow(org)
    await group(org, "Finance", "finance")
    fresh = actor("emma", groups=["finance"])
    key = (await make_key({"emma": fresh, "tenant": org["tenant"]}))["key"]
    assert (await rpc(client, key, "tools/list")).status_code == 200
    sql(db_admin_dsn, "UPDATE users SET groups_token_at = now() - interval '25 hours'")
    assert (await rpc(client, key, "tools/list")).status_code == 401
    await actor("emma", groups=["finance"]).call("GET", "/me")
    assert (await rpc(client, key, "tools/list")).status_code == 200
    # Someone in no linked group is not tied to signing in.
    other = (await make_key(org, who="kim"))["key"]
    assert (await rpc(client, other, "tools/list")).status_code == 200


async def test_a_service_account_reads_what_it_was_given(  # type: ignore[no-untyped-def]
    client, engine, runtime, org, actor, db_admin_dsn
) -> None:
    t = org["tenant"]
    await allow(org)
    mine = (await doc_ready(engine, runtime, org))["document_id"]
    secret = (await doc_ready(engine, runtime, org, data=SECRET, title="Salaries", name="pay.md"))[
        "document_id"
    ]
    path = "/admin/service-accounts"
    assert (await org["kim"].call("POST", path, t, json={"name": "Bot"})).status_code == 403
    made = await org["alice"].call("POST", path, t, json={"name": "Help desk bot"})
    assert made.status_code == 201, made.text
    bot = made.json()["user_id"]
    listed = (await org["alice"].call("GET", path, t)).json()
    assert [(a["user_id"], a["name"]) for a in listed] == [(bot, "Help desk bot")]

    people = (await org["alice"].call("GET", "/members", t)).json()
    assert [m["role"] for m in people if m["kind"] == "service"] == ["employee"]
    r = await org["alice"].call("PATCH", f"/members/{bot}", t, json={"role": "admin"})
    assert r.status_code == 409 and r.json()["code"] == "service_account"
    team = await group(org, "Team")
    r = await org["alice"].call("PUT", f"/groups/{team}/members/{bot}", t)
    assert r.status_code == 409 and r.json()["code"] == "service_account"
    r = await org["alice"].call("POST", f"/documents/{secret}/owner", t, json={"user_id": bot})
    assert r.status_code == 422 or r.status_code == 409, r.text

    grant = {"principal_type": "user", "principal_id": bot, "permission": "read"}
    r = await org["kim"].call("PUT", f"/documents/{mine}/acl", t, json={"grants": [grant]})
    assert r.status_code in (200, 201, 204), r.text
    await relay_outbox(engine, runtime)  # let the search index learn who can read it
    made_key = await org["alice"].call("POST", f"{path}/{bot}/keys", t, json={"name": "k"})
    assert made_key.status_code == 201, made_key.text
    key = made_key.json()["key"]
    found = await tool(client, key, "search", query="annual leave days salaries director")
    assert {h["document_id"] for h in found["results"]} == {mine}

    # Nobody signs in as it, even with a token the provider signed for its subject.
    (subject,) = sql(db_admin_dsn, "SELECT identity_subject FROM users WHERE id = %s", bot)[0]
    assert (await actor("x", subject=subject).call("GET", "/me")).status_code == 401
    # Keys for people are not made this way.
    emma_id = await org["emma"].user_id()
    r = await org["alice"].call("POST", f"{path}/{emma_id}/keys", t, json={"name": "k"})
    assert r.status_code == 404

    assert (await org["alice"].call("DELETE", f"/members/{bot}", t)).status_code == 204
    assert (await rpc(client, key, "tools/list")).status_code == 401


async def test_the_database_refuses_a_service_account_from_a_non_admin(org, engine) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from atlas.db.session import request_session

    kim = uuid.UUID(await org["kim"].user_id())
    with pytest.raises(DBAPIError, match="only a workspace admin"):
        async with request_session(engine, user_id=kim, tenant_id=org["tenant"]) as db:
            await db.execute(text("SELECT atlas_create_service_account('sneaky')"))


async def test_one_person_can_run_only_so_many_workspaces(client, actor) -> None:  # type: ignore[no-untyped-def]
    zed = actor("zed")
    for i in range(get_settings().max_workspaces_per_person):
        await make_workspace(zed, f"W{i}")
    r = await zed.call("POST", "/workspaces", json={"name": "one more"})
    assert r.status_code == 409 and r.json()["code"] == "workspace_limit"
    # Being a member of someone else's doesn't count.
    ann = actor("ann")
    theirs = await make_workspace(ann, "Ann's")
    await add_member(ann, theirs, zed, "zed@example.test", "employee")
