"""GET /documents/{id}/text shows what was read from a file, to the people who may read it."""

import uuid

import pytest

from helpers import add_member, make_workspace
from test_ingestion_api import ingest, upload
from test_parsers_formats import pptx_bytes

LEAVE = (
    b"# Leave\n\nFull-time staff receive 25 days of annual leave.\n\n"
    b"# Expenses\n\nSubmit receipts within 30 days.\n"
)


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma, audrey, eve = (actor(n) for n in ("alice", "kim", "emma", "audrey", "eve"))
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, audrey, "audrey@example.test", "auditor")
    other = await make_workspace(eve, "Other")
    return {
        "tenant": tenant,
        "other": other,
        "alice": alice,
        "kim": kim,
        "emma": emma,
        "audrey": audrey,
        "eve": eve,
    }


async def ready(engine, runtime, org, name="leave.md", data=LEAVE):  # type: ignore[no-untyped-def]
    body = (await upload(org["kim"], org["tenant"], name, data)).json()
    assert await ingest(engine, runtime, org["tenant"], body) == "succeeded"
    return body


async def text_of(who, tenant, doc, **params):  # type: ignore[no-untyped-def]
    return await who.call("GET", f"/documents/{doc}/text", tenant, params=params)


async def test_the_owner_sees_the_passages_in_order(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    resp = await text_of(org["kim"], org["tenant"], body["document_id"])
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["version_number"] == 1 and out["filename"] == "leave.md"
    assert out["locator"] == "section" and out["total"] == 2
    assert [p["section"] for p in out["passages"]] == ["Leave", "Expenses"]
    assert [p["ordinal"] for p in out["passages"]] == [0, 1]
    assert "25 days" in out["passages"][0]["text"]


async def test_paging(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    resp = await text_of(org["kim"], org["tenant"], body["document_id"], offset=1, limit=1)
    out = resp.json()
    assert out["total"] == 2 and [p["section"] for p in out["passages"]] == ["Expenses"]
    assert (
        await text_of(org["kim"], org["tenant"], body["document_id"], limit=0)
    ).status_code == 422


async def test_slides_are_labelled_as_slides(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org, "deck.pptx", pptx_bytes())
    out = (await text_of(org["kim"], org["tenant"], body["document_id"])).json()
    assert out["locator"] == "slide" and out["passages"][0]["page"] == 1


async def test_a_new_version_replaces_the_text(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await ready(engine, runtime, org)
    files = {"file": ("leave.md", LEAVE.replace(b"25", b"28"), "text/markdown")}
    v2 = (
        await org["kim"].call("POST", f"/documents/{body['document_id']}/versions", t, files=files)
    ).json()
    # Until version 2 is ready, the readable text is still version 1.
    assert (await text_of(org["kim"], t, body["document_id"])).json()["version_number"] == 1
    await ingest(engine, runtime, t, v2)
    out = (await text_of(org["kim"], t, body["document_id"])).json()
    assert out["version_number"] == 2 and "28 days" in out["passages"][0]["text"]


async def test_nothing_to_show_before_processing_finishes(runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = (await upload(org["kim"], org["tenant"])).json()
    resp = await text_of(org["kim"], org["tenant"], body["document_id"])
    assert resp.status_code == 409 and resp.json()["code"] == "not_ready"


async def test_only_people_who_may_read_the_document_can_see_its_text(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    doc = (await ready(engine, runtime, org))["document_id"]

    # Private by default: not the employee, and not the admin either, whatever their role.
    for who in ("emma", "alice"):
        assert (await text_of(org[who], t, doc)).status_code == 404, who
    # An auditor never reads content.
    assert (await text_of(org["audrey"], t, doc)).status_code == 404
    # Someone in another workspace, using this workspace's id and then their own.
    assert (await text_of(org["eve"], t, doc)).status_code in (403, 404)
    assert (await text_of(org["eve"], org["other"], doc)).status_code == 404

    # Share with Emma: she can read it. Revoke: she cannot, straight away.
    emma_id = await org["emma"].user_id()
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant]})
    assert (await text_of(org["emma"], t, doc)).status_code == 200
    await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": []})
    assert (await text_of(org["emma"], t, doc)).status_code == 404


async def test_a_deleted_document_has_no_text(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = (await ready(engine, runtime, org))["document_id"]
    assert (await org["kim"].call("DELETE", f"/documents/{doc}", t)).status_code == 204
    assert (await text_of(org["kim"], t, doc)).status_code == 404
    assert (await text_of(org["kim"], t, str(uuid.uuid4()))).status_code == 404
