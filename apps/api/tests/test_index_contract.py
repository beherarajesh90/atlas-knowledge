"""What every search backend must do, run against each one that is reachable.

The in-memory index always runs. OpenSearch and Qdrant run when they are reachable (or must,
when `ATLAS_TEST_OPENSEARCH_URL` or `ATLAS_TEST_QDRANT_URL` is set, as in CI). A backend added
later joins the `index` fixture and has to pass the same tests, including the ones about who may
see what.
"""

import os
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from atlas.ingestion.index import IndexedChunk, MemoryIndex, OpenSearchIndex, SearchIndex
from atlas.ingestion.qdrant_index import QdrantIndex

OPENSEARCH_URL = os.environ.get("ATLAS_TEST_OPENSEARCH_URL", "http://127.0.0.1:9200")
QDRANT_URL = os.environ.get("ATLAS_TEST_QDRANT_URL", "http://127.0.0.1:6333")
NEAR = [1.0, 0.0, 0.0, 0.0]
FAR = [0.0, 1.0, 0.0, 0.0]
MID = [0.7, 0.7, 0.0, 0.0]


async def _reachable(url: str, variable: str, name: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            (await c.get(url)).raise_for_status()
    except httpx.HTTPError as exc:
        if os.environ.get(variable):
            pytest.fail(f"{name} not reachable: {exc}")
        pytest.skip(f"{name} not reachable at {url}")


@pytest.fixture(params=["memory", "opensearch", "qdrant"])
async def index(request: pytest.FixtureRequest) -> AsyncIterator[SearchIndex]:
    if request.param == "memory":
        yield MemoryIndex()
    elif request.param == "opensearch":
        await _reachable(OPENSEARCH_URL, "ATLAS_TEST_OPENSEARCH_URL", "OpenSearch")
        name = f"atlas-test-{uuid.uuid4().hex[:8]}"
        idx = OpenSearchIndex(OPENSEARCH_URL, name, 4, refresh=True)
        await idx.ensure()
        yield idx
        async with httpx.AsyncClient(timeout=5) as c:
            await c.delete(f"{OPENSEARCH_URL}/{name}")
    else:
        await _reachable(QDRANT_URL, "ATLAS_TEST_QDRANT_URL", "Qdrant")
        qdrant = QdrantIndex(QDRANT_URL, f"atlas-test-{uuid.uuid4().hex[:8]}", 4)
        await qdrant.ensure()
        yield qdrant
        await qdrant.drop()


def chunk(
    tenant: uuid.UUID,
    doc: uuid.UUID,
    vec: list[float],
    principals: list[str],
    *,
    version: uuid.UUID | None = None,
    text: str = "alpha",
    section: str | None = None,
    ordinal: int = 0,
    chunk_id: uuid.UUID | None = None,
) -> IndexedChunk:
    return IndexedChunk(
        chunk_id or uuid.uuid4(),
        tenant,
        doc,
        version or uuid.uuid4(),
        ordinal,
        text,
        section,
        principals,
        vec,
    )


async def words(index: SearchIndex, tenant: uuid.UUID, who: str, query: str) -> set[uuid.UUID]:
    return {i for i, _ in await index.bm25(tenant, [who], query, 20)}


async def test_a_chunk_is_found_by_its_words_and_by_its_vector(index: SearchIndex) -> None:
    t = uuid.uuid4()
    a = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="annual leave policy")
    b = chunk(t, uuid.uuid4(), FAR, ["user:a"], text="expense claims")
    await index.upsert([a, b])
    assert await words(index, t, "user:a", "annual leave") == {a.chunk_id}
    got = await index.knn(t, ["user:a"], NEAR, 2)
    assert [i for i, _ in got] == [a.chunk_id, b.chunk_id]  # nearest first
    assert all(0.0 <= s <= 1.0 for _, s in got)
    assert got[0][1] > got[1][1]


async def test_a_vector_with_no_direction_finds_nothing_and_does_not_fail(
    index: SearchIndex,
) -> None:
    t = uuid.uuid4()
    await index.upsert([chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="something")])
    assert await index.knn(t, ["user:a"], [0.0, 0.0, 0.0, 0.0], 5) == []


async def test_nothing_comes_back_from_an_empty_index_or_an_empty_query(
    index: SearchIndex,
) -> None:
    t = uuid.uuid4()
    assert await index.bm25(t, ["user:a"], "anything", 5) == []
    assert await index.knn(t, ["user:a"], NEAR, 5) == []
    await index.upsert([chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="something")])
    assert await index.bm25(t, ["user:a"], "   ", 5) == []


async def test_one_tenant_never_sees_another_tenants_chunks(index: SearchIndex) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    ca = chunk(a, uuid.uuid4(), NEAR, ["group:g"], text="annual leave policy")
    cb = chunk(b, uuid.uuid4(), NEAR, ["group:g"], text="annual leave policy")
    await index.upsert([ca, cb])
    assert await words(index, a, "group:g", "annual leave") == {ca.chunk_id}
    assert {i for i, _ in await index.knn(a, ["group:g"], NEAR, 5)} == {ca.chunk_id}
    assert {i for i, _ in await index.knn(b, ["group:g"], NEAR, 5)} == {cb.chunk_id}


async def test_a_caller_sees_only_chunks_that_name_one_of_their_principals(
    index: SearchIndex,
) -> None:
    t = uuid.uuid4()
    team = chunk(t, uuid.uuid4(), NEAR, ["group:team"], text="roadmap review")
    me = chunk(t, uuid.uuid4(), NEAR, ["user:me"], text="roadmap review")
    everyone = chunk(t, uuid.uuid4(), NEAR, [f"workspace:{t}"], text="roadmap review")
    await index.upsert([team, me, everyone])
    both = ["user:me", f"workspace:{t}"]
    assert {i for i, _ in await index.bm25(t, both, "roadmap", 10)} == {
        me.chunk_id,
        everyone.chunk_id,
    }
    assert {i for i, _ in await index.knn(t, both, NEAR, 10)} == {me.chunk_id, everyone.chunk_id}
    assert await index.bm25(t, ["user:nobody"], "roadmap", 10) == []
    assert await index.knn(t, ["user:nobody"], NEAR, 10) == []
    assert await index.bm25(t, [], "roadmap", 10) == []
    assert await index.knn(t, [], NEAR, 10) == []


async def test_filtering_happens_inside_the_vector_search(index: SearchIndex) -> None:
    """Forty chunks the caller may not read sit closest to the query. Filtering after taking the
    top 3 would return nothing. Filtering inside the search returns the 3 they may read."""
    a, b = uuid.uuid4(), uuid.uuid4()
    await index.upsert([chunk(a, uuid.uuid4(), NEAR, ["user:other"]) for _ in range(40)])
    mine = [chunk(a, uuid.uuid4(), FAR, ["user:me"]) for _ in range(3)]
    await index.upsert(mine)
    await index.upsert([chunk(b, uuid.uuid4(), FAR, ["user:me"]) for _ in range(3)])
    got = await index.knn(a, ["user:me"], NEAR, 3)
    assert {i for i, _ in got} == {c.chunk_id for c in mine}
    assert await index.knn(a, ["user:nobody"], NEAR, 3) == []


async def test_a_page_never_has_more_than_k_results(index: SearchIndex) -> None:
    t = uuid.uuid4()
    await index.upsert(
        [chunk(t, uuid.uuid4(), MID, ["user:a"], text="shared words") for _ in range(12)]
    )
    assert len(await index.knn(t, ["user:a"], NEAR, 5)) == 5
    assert len(await index.bm25(t, ["user:a"], "shared", 5)) == 5


async def test_writing_a_chunk_again_replaces_it(index: SearchIndex) -> None:
    t, doc = uuid.uuid4(), uuid.uuid4()
    cid = uuid.uuid4()
    await index.upsert([chunk(t, doc, NEAR, ["user:a"], text="first draft", chunk_id=cid)])
    await index.upsert([chunk(t, doc, FAR, ["user:a"], text="final copy", chunk_id=cid)])
    assert await words(index, t, "user:a", "first") == set()
    assert await words(index, t, "user:a", "final") == {cid}
    assert [i for i, _ in await index.knn(t, ["user:a"], FAR, 5)] == [cid]


async def test_changing_a_documents_principals_moves_all_its_chunks(index: SearchIndex) -> None:
    t, doc, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    one = chunk(t, doc, NEAR, ["user:a"], text="old text", ordinal=0)
    two = chunk(t, doc, NEAR, ["user:a"], text="new text", ordinal=1)
    untouched = chunk(t, other, NEAR, ["user:a"], text="other text")
    await index.upsert([one, two, untouched])
    await index.set_principals(t, doc, ["user:b"])
    assert await words(index, t, "user:a", "text") == {untouched.chunk_id}
    assert await words(index, t, "user:b", "text") == {one.chunk_id, two.chunk_id}
    assert {i for i, _ in await index.knn(t, ["user:b"], NEAR, 10)} == {one.chunk_id, two.chunk_id}


async def test_a_principals_change_in_one_tenant_does_not_touch_another(
    index: SearchIndex,
) -> None:
    a, b, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ca = chunk(a, doc, NEAR, ["user:x"], text="same document id")
    cb = chunk(b, doc, NEAR, ["user:x"], text="same document id")
    await index.upsert([ca, cb])
    await index.set_principals(a, doc, ["user:y"])
    assert await words(index, b, "user:x", "document") == {cb.chunk_id}
    assert await words(index, a, "user:x", "document") == set()


async def test_old_versions_and_leftovers_can_be_removed(index: SearchIndex) -> None:
    t, doc = uuid.uuid4(), uuid.uuid4()
    old_v, new_v = uuid.uuid4(), uuid.uuid4()
    old = chunk(t, doc, NEAR, ["user:a"], version=old_v, text="old text")
    kept = chunk(t, doc, NEAR, ["user:a"], version=new_v, text="kept text")
    stale = chunk(t, doc, NEAR, ["user:a"], version=new_v, text="stale text")
    await index.upsert([old, kept, stale])
    await index.delete_other_versions(t, doc, new_v)
    assert await words(index, t, "user:a", "text") == {kept.chunk_id, stale.chunk_id}
    await index.delete_unlisted(t, new_v, [kept.chunk_id])
    assert await words(index, t, "user:a", "text") == {kept.chunk_id}
    await index.delete_document(t, doc)
    assert await words(index, t, "user:a", "text") == set()
    assert await index.knn(t, ["user:a"], NEAR, 5) == []


async def test_counting_a_document_finds_only_its_own_entries(index: SearchIndex) -> None:
    t, other, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert await index.count_document(t, doc) == 0
    await index.upsert(
        [
            chunk(t, doc, NEAR, ["user:a"]),
            chunk(t, doc, NEAR, ["user:b"]),
            chunk(t, uuid.uuid4(), NEAR, ["user:a"]),
        ]
    )
    assert await index.count_document(t, doc) == 2
    assert await index.count_document(other, doc) == 0
    await index.delete_document(t, doc)
    assert await index.count_document(t, doc) == 0


async def test_deleting_one_document_leaves_the_others(index: SearchIndex) -> None:
    t = uuid.uuid4()
    gone, stays = chunk(t, uuid.uuid4(), NEAR, ["user:a"]), chunk(t, uuid.uuid4(), NEAR, ["user:a"])
    await index.upsert([gone, stays])
    await index.delete_document(t, gone.document_id)
    assert {i for i, _ in await index.knn(t, ["user:a"], NEAR, 5)} == {stays.chunk_id}


async def test_identifiers_are_found_by_their_words_and_by_themselves(
    index: SearchIndex,
) -> None:
    t = uuid.uuid4()
    snake = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="session_timeout_minutes: 45")
    camel = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="Set maxLoginAttempts to five")
    dotted = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="flags.checkout_v2.owner")
    other = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="nothing relevant here")
    await index.upsert([snake, camel, dotted, other])
    assert snake.chunk_id in await words(index, t, "user:a", "what is the session timeout")
    assert camel.chunk_id in await words(index, t, "user:a", "maximum login attempts max login")
    assert dotted.chunk_id in await words(index, t, "user:a", "who owns the checkout flag")
    assert snake.chunk_id in await words(index, t, "user:a", "session_timeout_minutes")
    assert camel.chunk_id in await words(index, t, "user:a", "maxLoginAttempts")
    assert other.chunk_id not in await words(index, t, "user:a", "session timeout")


async def test_numbers_and_other_scripts_are_searchable(index: SearchIndex) -> None:
    t = uuid.uuid4()
    ticket = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="ticket 48213 was reopened")
    accents = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="Café résumé für Zürich")
    other = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="nothing here")
    await index.upsert([ticket, accents, other])
    assert await words(index, t, "user:a", "48213") == {ticket.chunk_id}
    assert await words(index, t, "user:a", "Zürich") == {accents.chunk_id}
    assert await words(index, t, "user:a", "café") == {accents.chunk_id}


async def test_a_heading_helps_a_chunk_match(index: SearchIndex) -> None:
    t = uuid.uuid4()
    headed = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="body only", section="Parental leave")
    plain = chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="body only")
    await index.upsert([headed, plain])
    got = await words(index, t, "user:a", "parental")
    assert got == {headed.chunk_id}


async def test_a_search_can_be_limited_to_some_documents(index: SearchIndex) -> None:
    t = uuid.uuid4()
    wanted, also, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    a = chunk(t, wanted, FAR, ["user:a"], text="roadmap review")
    b = chunk(t, also, FAR, ["user:a"], text="roadmap review")
    c = chunk(t, other, NEAR, ["user:a"], text="roadmap review")
    await index.upsert([a, b, c])
    only = [wanted]
    assert {i for i, _ in await index.bm25(t, ["user:a"], "roadmap", 10, only)} == {a.chunk_id}
    # The nearest passage is outside the list, so filtering afterwards would return nothing.
    assert {i for i, _ in await index.knn(t, ["user:a"], NEAR, 1, only)} == {a.chunk_id}
    two = [wanted, also]
    assert {i for i, _ in await index.knn(t, ["user:a"], NEAR, 10, two)} == {
        a.chunk_id,
        b.chunk_id,
    }


async def test_left_out_documents_do_not_use_up_places(index: SearchIndex) -> None:
    """Replaced documents are excluded inside the search, so the others still fill the page."""
    t, old, new = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    outdated = [chunk(t, old, NEAR, ["user:a"], ordinal=i) for i in range(6)]
    current = [chunk(t, new, MID, ["user:a"], ordinal=i) for i in range(3)]
    await index.upsert(outdated + current)
    wanted = {c.chunk_id for c in current}
    by_vector = await index.knn(t, ["user:a"], NEAR, 3, without=[old])
    by_words = await index.bm25(t, ["user:a"], "alpha", 3, without=[old])
    assert {i for i, _ in by_vector} == wanted
    assert {i for i, _ in by_words} == wanted
    assert await index.knn(t, ["user:a"], NEAR, 3, documents=[old], without=[old]) == []
    assert await index.bm25(t, ["user:a"], "alpha", 3, without=[old, new]) == []


async def test_an_empty_document_list_finds_nothing(index: SearchIndex) -> None:
    """None means no limit. An empty list must not be taken for that."""
    t = uuid.uuid4()
    await index.upsert([chunk(t, uuid.uuid4(), NEAR, ["user:a"], text="roadmap")])
    assert await index.bm25(t, ["user:a"], "roadmap", 10, []) == []
    assert await index.knn(t, ["user:a"], NEAR, 10, []) == []
    assert len(await index.bm25(t, ["user:a"], "roadmap", 10, None)) == 1


async def test_naming_a_document_does_not_open_it(index: SearchIndex) -> None:
    t, doc = uuid.uuid4(), uuid.uuid4()
    await index.upsert([chunk(t, doc, NEAR, ["user:owner"], text="salaries")])
    assert await index.bm25(t, ["user:a"], "salaries", 10, [doc]) == []
    assert await index.knn(t, ["user:a"], NEAR, 10, [doc]) == []
    assert await index.knn(uuid.uuid4(), ["user:owner"], NEAR, 10, [doc]) == []


async def test_a_limit_does_not_change_the_score(index: SearchIndex) -> None:
    """The similarity gate compares this number with a threshold, so a limited search, which may
    be computed another way, has to score on the same scale."""
    t, doc = uuid.uuid4(), uuid.uuid4()
    await index.upsert([chunk(t, doc, v, ["user:a"]) for v in (NEAR, MID, FAR)])
    wide = await index.knn(t, ["user:a"], NEAR, 3)
    narrow = await index.knn(t, ["user:a"], NEAR, 3, [doc])
    assert [i for i, _ in narrow] == [i for i, _ in wide]
    assert [s for _, s in narrow] == pytest.approx([s for _, s in wide], abs=1e-4)
