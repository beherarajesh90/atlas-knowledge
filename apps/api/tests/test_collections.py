"""Collections: labels on documents. They never give access, and a name is shown only to someone
who can already read something inside."""

import json
import uuid

import pytest

from helpers import add_member, make_workspace


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    """alice admin, kim knowledge manager, emma employee, audrey auditor."""
    alice, kim, emma, audrey = (actor(n) for n in ("alice", "kim", "emma", "audrey"))
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, audrey, "audrey@example.test", "auditor")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma, "audrey": audrey}


async def _doc(o, title="Leave policy", who="kim"):  # type: ignore[no-untyped-def]
    r = await o[who].call("POST", "/documents", o["tenant"], json={"title": title})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _collection(o, name="HR", who="kim"):  # type: ignore[no-untyped-def]
    r = await o[who].call("POST", "/collections", o["tenant"], json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _tag(o, document, collections, who="kim"):  # type: ignore[no-untyped-def]
    return await o[who].call(
        "PUT",
        f"/documents/{document}/collections",
        o["tenant"],
        json={"collection_ids": collections},
    )


async def _grant(o, document, person, permission="read"):  # type: ignore[no-untyped-def]
    r = await o["kim"].call(
        "PUT",
        f"/documents/{document}/acl",
        o["tenant"],
        json={
            "grants": [
                {
                    "principal_type": "user",
                    "principal_id": await o[person].user_id(),
                    "permission": permission,
                }
            ]
        },
    )
    assert r.status_code == 200, r.text


async def _list(o, who):  # type: ignore[no-untyped-def]
    r = await o[who].call("GET", "/collections", o["tenant"])
    assert r.status_code == 200, r.text
    return [(c["name"], c["documents"]) for c in r.json()]


async def test_curators_create_rename_and_delete(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    hr = await _collection(org, "HR", "kim")
    legal = await _collection(org, "Legal", "alice")
    r = await org["alice"].call("PATCH", f"/collections/{hr}", t, json={"name": " People "})
    assert r.status_code == 200 and r.json()["name"] == "People"
    assert await _list(org, "kim") == [("Legal", 0), ("People", 0)]
    assert (await org["kim"].call("DELETE", f"/collections/{legal}", t)).status_code == 204
    assert await _list(org, "kim") == [("People", 0)]


async def test_others_cannot_create_rename_or_delete(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    hr = await _collection(org)
    for who in ("emma", "audrey"):
        r = await org[who].call("POST", "/collections", t, json={"name": "Mine"})
        assert r.status_code == 403, who
        r = await org[who].call("PATCH", f"/collections/{hr}", t, json={"name": "Mine"})
        assert r.status_code == 403, who
        assert (await org[who].call("DELETE", f"/collections/{hr}", t)).status_code == 403, who


async def test_names_are_unique_ignoring_case_and_space(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await _collection(org, "HR")
    other = await _collection(org, "Legal")
    r = await org["kim"].call("POST", "/collections", t, json={"name": " hr "})
    assert r.status_code == 409 and r.json()["code"] == "collection_exists"
    r = await org["kim"].call("PATCH", f"/collections/{other}", t, json={"name": "Hr"})
    assert r.status_code == 409
    for bad in ("   ", "", "x" * 81):
        r = await org["kim"].call("POST", "/collections", t, json={"name": bad})
        assert r.status_code == 422, repr(bad)


async def test_a_name_is_seen_only_with_something_readable_inside(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    hr = await _collection(org, "Acme acquisition")
    first, second = await _doc(org, "One"), await _doc(org, "Two")
    assert (await _tag(org, first, [hr])).status_code == 200
    assert (await _tag(org, second, [hr])).status_code == 200

    assert await _list(org, "emma") == []
    await _grant(org, first, "emma")
    assert await _list(org, "emma") == [("Acme acquisition", 1)]
    assert await _list(org, "kim") == [("Acme acquisition", 2)]
    # An admin sees the name by role, but counts only what they can read.
    assert await _list(org, "alice") == [("Acme acquisition", 0)]
    assert await _list(org, "audrey") == []

    r = await org["emma"].call("GET", f"/documents/{first}/collections", t)
    assert [c["name"] for c in r.json()] == ["Acme acquisition"]
    for who in ("audrey", "alice"):
        r = await org[who].call("GET", f"/documents/{first}/collections", t)
        assert r.status_code == 404, who
    r = await org["emma"].call("GET", f"/documents/{second}/collections", t)
    assert r.status_code == 404


async def test_tagging_needs_a_curator_who_manages_the_document(org) -> None:  # type: ignore[no-untyped-def]
    hr = await _collection(org)
    doc = await _doc(org)
    # An admin without a grant gets the same answer as for a made-up document.
    assert (await _tag(org, doc, [hr], "alice")).status_code == 404
    await _grant(org, doc, "emma", "manage")
    assert (await _tag(org, doc, [hr], "emma")).status_code == 403
    assert (await _tag(org, doc, [hr], "audrey")).status_code == 404
    assert await _list(org, "kim") == [("HR", 0)]


async def test_setting_collections_replaces_them(org) -> None:  # type: ignore[no-untyped-def]
    hr, legal = await _collection(org, "HR"), await _collection(org, "Legal")
    doc = await _doc(org)
    r = await _tag(org, doc, [hr, hr])
    assert [c["name"] for c in r.json()] == ["HR"]
    r = await _tag(org, doc, [legal])
    assert [c["name"] for c in r.json()] == ["Legal"]
    assert await _list(org, "kim") == [("HR", 0), ("Legal", 1)]
    assert (await _tag(org, doc, [str(uuid.uuid4())])).status_code == 404
    assert await _list(org, "kim") == [("HR", 0), ("Legal", 1)]


async def test_another_workspace_sees_and_touches_nothing(org, actor) -> None:  # type: ignore[no-untyped-def]
    hr = await _collection(org)
    doc = await _doc(org)
    await _tag(org, doc, [hr])
    mallory = actor("mallory")
    other = await make_workspace(mallory, "Evil")
    assert (await mallory.call("GET", "/collections", other)).json() == []
    for method, path, body in (
        ("PATCH", f"/collections/{hr}", {"name": "x"}),
        ("DELETE", f"/collections/{hr}", None),
        ("GET", f"/documents/{doc}/collections", None),
        ("PUT", f"/documents/{doc}/collections", {"collection_ids": [hr]}),
    ):
        r = await mallory.call(method, path, other, json=body)
        assert r.status_code == 404, (method, path)
    mine = (await mallory.call("POST", "/documents", other, json={"title": "t"})).json()["id"]
    r = await mallory.call(
        "PUT", f"/documents/{mine}/collections", other, json={"collection_ids": [hr]}
    )
    assert r.status_code == 404


async def test_deleting_a_document_or_collection(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    hr = await _collection(org)
    keep, gone = await _doc(org, "Keep"), await _doc(org, "Gone")
    await _tag(org, keep, [hr])
    await _tag(org, gone, [hr])
    assert (await org["kim"].call("DELETE", f"/documents/{gone}", t)).status_code == 204
    assert await _list(org, "kim") == [("HR", 1)]
    assert (await org["kim"].call("DELETE", f"/collections/{hr}", t)).status_code == 204
    assert (await org["kim"].call("GET", f"/documents/{keep}", t)).status_code == 200
    assert (await org["kim"].call("GET", f"/documents/{keep}/collections", t)).json() == []


async def test_audit_events_hold_ids_and_no_names(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    hr = await _collection(org, "Project Nightjar")
    doc = await _doc(org)
    await _tag(org, doc, [hr])
    await org["kim"].call("PATCH", f"/collections/{hr}", t, json={"name": "Project Heron"})
    await _tag(org, doc, [])
    await org["kim"].call("DELETE", f"/collections/{hr}", t)
    events = (await org["audrey"].call("GET", "/admin/audit-events?limit=100", t)).json()["items"]
    mine = [e for e in events if "collection" in e["action"]]
    assert sorted(e["action"] for e in mine) == [
        "collection.create",
        "collection.delete",
        "collection.document_add",
        "collection.document_remove",
        "collection.rename",
    ]
    assert "Nightjar" not in json.dumps(events) and "Heron" not in json.dumps(events)
    added = next(e for e in mine if e["action"] == "collection.document_add")
    assert added["resource_id"] == doc and added["detail"] == {"collection_id": hr}


async def test_document_list_filters_by_title_and_collection(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    hr = await _collection(org)
    tagged = await _doc(org, "Leave policy 100%")
    await _doc(org, "Leave rota")
    await _tag(org, tagged, [hr])

    async def titles(who: str, query: str) -> list[str]:
        r = await org[who].call("GET", f"/documents?{query}", t)
        assert r.status_code == 200, r.text
        return sorted(d["title"] for d in r.json()["items"])

    assert await titles("kim", "q=LEAVE") == ["Leave policy 100%", "Leave rota"]
    assert await titles("kim", "q=100%25") == ["Leave policy 100%"]
    assert await titles("kim", "q=_") == []
    assert await titles("kim", f"collection_id={hr}") == ["Leave policy 100%"]
    assert await titles("kim", f"collection_id={hr}&q=rota") == []
    assert await titles("kim", f"collection_id={uuid.uuid4()}") == []
    assert await titles("emma", f"collection_id={hr}") == []


async def test_tagging_with_a_collection_deleted_meanwhile_is_not_found(org, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The check passes, then the insert finds the collection gone."""
    document = await _doc(org)
    gone = uuid.uuid4()

    async def still_there(db, role, ids=None):  # type: ignore[no-untyped-def]
        return [(i, "Gone", 0) for i in ids or []]

    monkeypatch.setattr("atlas.api.v1.collections.visible", still_there)
    assert (await _tag(org, document, [str(gone)])).status_code == 404
