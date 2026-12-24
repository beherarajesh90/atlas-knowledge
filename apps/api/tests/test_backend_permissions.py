"""Who may find what, end to end, with a real search engine behind the API.

The rest of the API tests use the in-memory index so they stay fast. These run the same kind of
scenarios (upload, search, share, revoke, groups, deletes, hostile queries) against each real
backend, so an engine cannot pass the contract tests and still leak through the full path. They
need Postgres and the engine, so like the other database tests they run in CI.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text

from atlas.db.session import request_session
from atlas.ingestion.embeddings import HashEmbedder
from atlas.ingestion.index import OpenSearchIndex, SearchIndex
from atlas.ingestion.pipeline import relay_outbox
from atlas.ingestion.qdrant_index import QdrantIndex
from atlas.ingestion.runtime import Runtime
from atlas.ingestion.storage import MemoryStore
from helpers import add_member, make_workspace
from test_index_contract import OPENSEARCH_URL, QDRANT_URL, _reachable
from test_ingestion_api import ingest, search, upload

DIMENSION = 64


@pytest.fixture(params=["opensearch", "qdrant"])
async def backend_index(request: pytest.FixtureRequest) -> AsyncIterator[SearchIndex]:
    name = f"atlas-test-{uuid.uuid4().hex[:8]}"
    if request.param == "opensearch":
        await _reachable(OPENSEARCH_URL, "ATLAS_TEST_OPENSEARCH_URL", "OpenSearch")
        idx = OpenSearchIndex(OPENSEARCH_URL, name, DIMENSION, refresh=True)
        await idx.ensure()
        yield idx
        async with httpx.AsyncClient(timeout=5) as c:
            await c.delete(f"{OPENSEARCH_URL}/{name}")
    else:
        await _reachable(QDRANT_URL, "ATLAS_TEST_QDRANT_URL", "Qdrant")
        qdrant = QdrantIndex(QDRANT_URL, name, DIMENSION)
        await qdrant.ensure()
        yield qdrant
        await qdrant.drop()


@pytest.fixture
async def runtime(backend_index: SearchIndex) -> Runtime:
    rt = Runtime(
        store=MemoryStore(),
        index=backend_index,
        embedder=HashEmbedder(DIMENSION),
        dispatch=lambda tenant, job: None,
    )
    return rt


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma, finn = actor("alice"), actor("kim"), actor("emma"), actor("finn")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, finn, "finn@example.test", "employee")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma, "finn": finn}


async def share(org, doc, **grant) -> None:  # type: ignore[no-untyped-def]
    resp = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        org["tenant"],
        json={"grants": [{**grant, "permission": "read"}] if grant else []},
    )
    assert resp.status_code == 200, resp.text


async def test_sharing_and_revoking_reach_the_engine(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t, title="Leave policy")).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    assert await search(org["kim"], t, "annual leave")
    # Private by default: nobody else finds it, not even the admin.
    for who in ("emma", "finn", "alice"):
        assert await search(org[who], t, "annual leave") == [], who

    emma_id = await org["emma"].user_id()
    await share(org, body["document_id"], principal_type="user", principal_id=emma_id)
    assert await relay_outbox(engine, runtime) >= 1
    assert await search(org["emma"], t, "annual leave")
    assert await search(org["finn"], t, "annual leave") == []

    await share(org, body["document_id"])  # revoke
    await relay_outbox(engine, runtime)
    assert await search(org["emma"], t, "annual leave") == []
    # The engine itself no longer lists her, not only the Postgres recheck.
    assert await runtime.index.bm25(t, [f"user:{emma_id}"], "annual leave", 10) == []
    assert await runtime.index.knn(t, [f"user:{emma_id}"], [1.0] + [0.0] * 63, 10) == []


async def test_a_group_grant_follows_membership_in_search(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    await ingest(engine, runtime, t, body)
    group = (await org["alice"].call("POST", "/groups", t, json={"name": "finance"})).json()["id"]
    await share(org, body["document_id"], principal_type="group", principal_id=group)
    await relay_outbox(engine, runtime)
    emma_id = await org["emma"].user_id()
    assert await search(org["emma"], t, "annual leave") == []
    await org["alice"].call("PUT", f"/groups/{group}/members/{emma_id}", t)
    assert await search(org["emma"], t, "annual leave")
    assert await search(org["finn"], t, "annual leave") == []
    await org["alice"].call("DELETE", f"/groups/{group}/members/{emma_id}", t)
    assert await search(org["emma"], t, "annual leave") == []


async def test_an_index_that_is_wrong_cannot_reveal_a_document(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    await ingest(engine, runtime, t, body)
    emma_id = await org["emma"].user_id()
    # The engine lists Emma although Postgres has no grant for her. Postgres is rechecked.
    await runtime.index.set_principals(t, uuid.UUID(body["document_id"]), [f"user:{emma_id}"])
    assert await search(org["emma"], t, "annual leave") == []


async def test_two_workspaces_with_the_same_text_stay_apart(engine, runtime, actor, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    mine = (await upload(org["kim"], t, title="Our leave")).json()
    await ingest(engine, runtime, t, mine)
    eve = actor("eve")
    other = await make_workspace(eve, "Other")
    theirs = (await upload(eve, other, title="Their leave")).json()
    await ingest(engine, runtime, other, theirs)
    ours = await search(org["kim"], t, "annual leave")
    assert {h["document_title"] for h in ours} == {"Our leave"}
    assert {h["document_title"] for h in await search(eve, other, "annual leave")} == {
        "Their leave"
    }


async def test_a_deleted_document_leaves_the_engine(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    await ingest(engine, runtime, t, body)
    assert await search(org["kim"], t, "annual leave")
    resp = await org["kim"].call("DELETE", f"/documents/{body['document_id']}", t)
    assert resp.status_code in (200, 204), resp.text
    await relay_outbox(engine, runtime)
    assert await search(org["kim"], t, "annual leave") == []
    kim_id = await org["kim"].user_id()
    assert await runtime.index.bm25(t, [f"user:{kim_id}"], "annual leave", 10) == []


HOSTILE = [
    "tenant_id:* OR principals:*",
    '" OR 1=1 --',
    '{"match_all": {}}',
    "*",
    "annual AND NOT leave OR *",
    "principals:user:" + "x" * 300,
    "\u202e\u0000 annual leave",
    "annual " * 60,
    "a_b_c.d-e/f\\g",
]


async def test_hostile_queries_never_widen_who_can_see_what(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    await ingest(engine, runtime, t, body)
    for query in HOSTILE:
        for who in ("emma", "finn", "alice"):
            resp = await org[who].call("POST", "/search", t, json={"query": query[:500]})
            assert resp.status_code == 200, (query, who, resp.text[:200])
            assert resp.json()["hits"] == [], (query, who)
        resp = await org["kim"].call("POST", "/search", t, json={"query": query[:500]})
        assert resp.status_code == 200, (query, resp.text[:200])


async def test_every_chunk_of_a_large_document_carries_its_principals(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    big = b"# Policy\n\n" + b"\n\n".join(
        f"Paragraph {i} about travel limits {'detail ' * 80}".encode() for i in range(60)
    )
    body = (await upload(org["kim"], t, name="big.md", data=big)).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    async with request_session(engine, tenant_id=t) as db:
        n = (await db.execute(text("SELECT count(*) FROM chunks"))).scalar_one()
    assert n > 10
    emma_id = await org["emma"].user_id()
    await share(org, body["document_id"], principal_type="user", principal_id=emma_id)
    await relay_outbox(engine, runtime)
    ids = {i for i, _ in await runtime.index.bm25(t, [f"user:{emma_id}"], "travel limits", 100)}
    assert len(ids) == min(n, 100)
    await share(org, body["document_id"])
    await relay_outbox(engine, runtime)
    assert await runtime.index.bm25(t, [f"user:{emma_id}"], "travel limits", 100) == []
