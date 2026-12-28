"""Searching within collections or one document. A scope only ever narrows: it never opens a
document, and a scope that resolves to nothing finds nothing."""

import uuid

import pytest
from sqlalchemy import text

from atlas.db.session import request_session
from atlas.ingestion.qdrant_index import QdrantIndex
from test_answers import doc_ready, org  # noqa: F401  (the fixture)

INDIA = b"# Leave\n\nStaff in India receive 24 days of annual leave.\n"
US = b"# Leave\n\nStaff in the US receive 15 days of annual leave.\n"


@pytest.fixture
async def two(engine, runtime, org):  # type: ignore[no-untyped-def]  # noqa: F811
    """Two documents, each in its own collection. emma can read the Indian one only."""
    india = await doc_ready(
        engine, runtime, org, data=INDIA, title="India leave", share_with=org["emma"]
    )
    us = await doc_ready(engine, runtime, org, data=US, title="US leave")
    org["india"], org["us"] = india["document_id"], us["document_id"]
    org["in"] = await collection(org, "India", [org["india"]])
    org["usa"] = await collection(org, "USA", [org["us"]])
    return org


async def collection(o, name, documents):  # type: ignore[no-untyped-def]
    t = o["tenant"]
    made = await o["kim"].call("POST", "/collections", t, json={"name": name})
    assert made.status_code == 201, made.text
    for document in documents:
        r = await o["kim"].call("GET", f"/documents/{document}/collections", t)
        ids = [c["id"] for c in r.json()] + [made.json()["id"]]
        r = await o["kim"].call(
            "PUT", f"/documents/{document}/collections", t, json={"collection_ids": ids}
        )
        assert r.status_code == 200, r.text
    return made.json()["id"]


async def find(o, who, scope, query="annual leave"):  # type: ignore[no-untyped-def]
    body = {"query": query} if scope is None else {"query": query, "scope": scope}
    return await o[who].call("POST", "/search", o["tenant"], json=body)


async def titles(o, who, scope):  # type: ignore[no-untyped-def]
    r = await find(o, who, scope)
    assert r.status_code == 200, r.text
    return sorted(h["document_title"] for h in r.json()["hits"])


async def test_search_within_collections_or_one_document(two) -> None:  # type: ignore[no-untyped-def]
    assert await titles(two, "kim", None) == ["India leave", "US leave"]
    assert await titles(two, "kim", {"collection_ids": [two["in"]]}) == ["India leave"]
    both = {"collection_ids": [two["in"], two["usa"]]}
    assert await titles(two, "kim", both) == ["India leave", "US leave"]
    assert await titles(two, "kim", {"document_id": two["us"]}) == ["US leave"]


async def test_a_document_in_two_chosen_collections_appears_once(two) -> None:  # type: ignore[no-untyped-def]
    also = await collection(two, "Also India", [two["india"]])
    r = await find(two, "kim", {"collection_ids": [two["in"], also, two["in"]]})
    assert [h["document_title"] for h in r.json()["hits"]] == ["India leave"]


async def test_nothing_in_scope_finds_nothing_and_asks_no_model(two, runtime) -> None:  # type: ignore[no-untyped-def]
    empty = await collection(two, "Empty", [])

    async def explode(query: str) -> list[float]:
        raise AssertionError("an empty scope must not be searched")

    runtime.embedder.embed_query = explode
    assert await titles(two, "kim", {"collection_ids": [empty]}) == []


async def test_a_scope_must_name_one_kind_of_thing(two) -> None:  # type: ignore[no-untyped-def]
    for bad in (
        {},
        {"collection_ids": []},
        {"collection_ids": [two["in"]], "document_id": two["us"]},
        {"collection_ids": [str(uuid.uuid4()) for _ in range(11)]},
        {"colection_ids": [two["in"]]},
    ):
        assert (await find(two, "kim", bad)).status_code == 422, bad


async def test_hidden_and_made_up_ids_get_the_same_answer(two) -> None:  # type: ignore[no-untyped-def]
    def shape(r):  # type: ignore[no-untyped-def]
        body = r.json()
        body.pop("request_id")
        return r.status_code, body

    for kind, hidden in (("collection_ids", two["usa"]), ("document_id", two["us"])):
        made_up = str(uuid.uuid4())
        value = [hidden] if kind == "collection_ids" else hidden
        other = [made_up] if kind == "collection_ids" else made_up
        refused = shape(await find(two, "emma", {kind: value}))
        assert refused[0] == 404
        assert refused == shape(await find(two, "emma", {kind: other}))
    # One hidden collection among visible ones refuses the whole request.
    both = {"collection_ids": [two["in"], two["usa"]]}
    assert (await find(two, "emma", both)).status_code == 404


async def test_a_scope_never_opens_a_document(two) -> None:  # type: ignore[no-untyped-def]
    t = two["tenant"]
    # The US document joins a collection emma can see. She still can't read it.
    r = await two["kim"].call(
        "PUT",
        f"/documents/{two['us']}/collections",
        t,
        json={"collection_ids": [two["in"]]},
    )
    assert r.status_code == 200
    assert await titles(two, "emma", {"collection_ids": [two["in"]]}) == ["India leave"]


async def test_the_database_check_applies_the_scope_too(two, runtime, engine) -> None:  # type: ignore[no-untyped-def]
    """An index that ignored the filter would still not widen the answer."""
    real_bm25, real_knn = runtime.index.bm25, runtime.index.knn

    async def bm25(tenant, principals, query, k, documents=None, without=None):  # type: ignore[no-untyped-def]
        return await real_bm25(tenant, principals, query, k)

    async def knn(tenant, principals, vector, k, documents=None, without=None):  # type: ignore[no-untyped-def]
        return await real_knn(tenant, principals, vector, k)

    runtime.index.bm25, runtime.index.knn = bm25, knn
    assert await titles(two, "kim", {"collection_ids": [two["in"]]}) == ["India leave"]


async def test_collections_are_invisible_without_a_workspace(two, engine) -> None:  # type: ignore[no-untyped-def]
    async with request_session(engine) as db:
        for table in ("collections", "collection_documents"):
            count = (await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()
            assert count == 0, table


def test_qdrant_scans_only_when_a_search_is_limited() -> None:
    index = QdrantIndex("http://unused", "unused", 4)
    assert "exact" not in index._search_params()
    assert index._search_params(scoped=True)["exact"] is True


async def test_a_scope_in_the_wrong_place_is_refused_not_ignored(two, runtime) -> None:  # type: ignore[no-untyped-def]
    """A client that gets the field wrong must not find itself searching everything."""
    t = two["tenant"]
    for path, asked in (("/search", "query"), ("/answers", "question")):
        for extra in (
            {"collection_ids": [two["in"]]},
            {"scopes": {"collection_ids": [two["in"]]}},
            {"scope": None},
        ):
            r = await two["kim"].call("POST", path, t, json={asked: "annual leave", **extra})
            assert r.status_code == 422, (path, extra, r.text)
    assert runtime.llm.calls == []


async def test_a_refused_document_on_an_answer_is_audited(two) -> None:  # type: ignore[no-untyped-def]
    t = two["tenant"]
    body = {"question": "annual leave", "scope": {"document_id": two["us"]}}
    assert (await two["emma"].call("POST", "/answers", t, json=body)).status_code == 404
    events = await two["alice"].call("GET", "/admin/audit-events?limit=100", t)
    denied = [e for e in events.json()["items"] if e["action"] == "access.denied"]
    assert two["us"] in [e["resource_id"] for e in denied]
