"""A lost search index is rebuilt from Postgres, with the same sharing rules."""

import pytest

from atlas.ingestion.index import MemoryIndex
from atlas.ingestion.pipeline import relay_outbox
from atlas.reindex import reindex_all
from helpers import add_member, make_workspace
from test_ingestion_api import ingest, search, upload


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma, finn = actor("alice"), actor("kim"), actor("emma"), actor("finn")
    t = await make_workspace(alice, "Acme")
    await add_member(alice, t, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, t, emma, "emma@example.test", "employee")
    await add_member(alice, t, finn, "finn@example.test", "employee")
    return {"t": t, "alice": alice, "kim": kim, "emma": emma, "finn": finn}


async def _share(org, doc_id, who):  # type: ignore[no-untyped-def]
    grant = {"principal_type": "user", "principal_id": await who.user_id(), "permission": "read"}
    resp = await org["kim"].call(
        "PUT", f"/documents/{doc_id}/acl", org["t"], json={"grants": [grant]}
    )
    assert resp.status_code == 200, resp.text


async def test_a_wiped_index_comes_back_with_the_same_visibility(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["t"]
    body = (await upload(org["kim"], t, title="Leave policy")).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    await _share(org, body["document_id"], org["emma"])
    await relay_outbox(engine, runtime)
    assert await search(org["emma"], t, "annual leave days")
    assert await search(org["finn"], t, "annual leave days") == []

    runtime.index = MemoryIndex()  # the index is lost
    assert await search(org["emma"], t, "annual leave days") == []

    documents, passages = await reindex_all(engine, runtime)
    assert documents == 1 and passages >= 2
    assert await search(org["emma"], t, "annual leave days")
    assert await search(org["kim"], t, "annual leave days")  # the owner
    assert await search(org["finn"], t, "annual leave days") == []  # still no access
    assert await search(org["alice"], t, "annual leave days") == []  # admins read no content


async def test_rebuilding_twice_changes_nothing_and_skips_deleted_documents(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["t"]
    keep = (await upload(org["kim"], t, title="Keep")).json()
    gone = (
        await upload(
            org["kim"], t, name="b.md", data=b"# Other\n\nPurple elephants dance.\n", title="Gone"
        )
    ).json()
    for body in (keep, gone):
        assert await ingest(engine, runtime, t, body) == "succeeded"
    assert (
        await org["kim"].call("DELETE", f"/documents/{gone['document_id']}", t)
    ).status_code == 204
    await relay_outbox(engine, runtime)

    runtime.index = MemoryIndex()
    first = await reindex_all(engine, runtime)
    again = await reindex_all(engine, runtime)
    assert first == again and first[0] == 1
    assert len(runtime.index.docs) == first[1]  # type: ignore[attr-defined]
    titles = {h["document_title"] for h in await search(org["kim"], t, "purple elephants")}
    assert "Gone" not in titles
