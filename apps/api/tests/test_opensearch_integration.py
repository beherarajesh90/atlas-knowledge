"""Runs against a real OpenSearch. Skipped when none is reachable, unless the URL is set
explicitly through ATLAS_TEST_OPENSEARCH_URL (as CI would), in which case it must be."""

import os
import uuid

import httpx
import pytest

from atlas.ingestion.index import IndexedChunk, OpenSearchIndex

URL = os.environ.get("ATLAS_TEST_OPENSEARCH_URL", "http://127.0.0.1:9200")


@pytest.fixture
async def index():  # type: ignore[no-untyped-def]
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            (await c.get(URL)).raise_for_status()
    except httpx.HTTPError as exc:
        if os.environ.get("ATLAS_TEST_OPENSEARCH_URL"):
            pytest.fail(f"OpenSearch not reachable: {exc}")
        pytest.skip(f"OpenSearch not reachable at {URL}")
    name = f"atlas-test-{uuid.uuid4().hex[:8]}"
    idx = OpenSearchIndex(URL, name, 4, refresh=True)
    await idx.ensure()
    yield idx
    async with httpx.AsyncClient(timeout=5) as c:
        await c.delete(f"{URL}/{name}")


def chunk(tenant, doc, vec, principals, version=None, text="alpha"):  # type: ignore[no-untyped-def]
    version = version or uuid.uuid4()
    return IndexedChunk(uuid.uuid4(), tenant, doc, version, 0, text, None, principals, vec)


async def test_filter_inside_knn_still_returns_a_full_page(index) -> None:  # type: ignore[no-untyped-def]
    a, b = uuid.uuid4(), uuid.uuid4()
    near, far = [1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]
    # Forty chunks the caller may not read sit closest to the query. A filter applied after
    # taking the top 3 would return nothing. Filtering inside the search returns the 3 they
    # may read.
    await index.upsert([chunk(a, uuid.uuid4(), near, ["user:other"]) for _ in range(40)])
    mine = [chunk(a, uuid.uuid4(), far, ["user:me"]) for _ in range(3)]
    await index.upsert(mine)
    await index.upsert([chunk(b, uuid.uuid4(), far, ["user:me"]) for _ in range(3)])
    got = await index.knn(a, ["user:me"], near, 3)
    assert {i for i, _ in got} == {c.chunk_id for c in mine}
    assert all(0.0 <= score <= 1.0 for _, score in got)
    assert await index.knn(a, ["user:nobody"], near, 3) == []


async def test_bm25_filters_by_tenant_and_principal(index) -> None:  # type: ignore[no-untyped-def]
    a, b = uuid.uuid4(), uuid.uuid4()
    ca = chunk(a, uuid.uuid4(), [1, 0, 0, 0], ["group:g"], text="annual leave policy")
    cb = chunk(b, uuid.uuid4(), [1, 0, 0, 0], ["group:g"], text="annual leave policy")
    await index.upsert([ca, cb])
    assert [i for i, _ in await index.bm25(a, ["group:g"], "annual leave", 10)] == [ca.chunk_id]
    assert await index.bm25(a, ["group:x"], "annual leave", 10) == []


async def test_principal_updates_versions_and_deletes(index) -> None:  # type: ignore[no-untyped-def]
    t, doc = uuid.uuid4(), uuid.uuid4()
    old = chunk(t, doc, [1, 0, 0, 0], ["user:a"], text="old text")
    new = chunk(t, doc, [1, 0, 0, 0], ["user:a"], text="new text")
    await index.upsert([old, new])
    await index.set_principals(t, doc, ["user:b"])
    assert await index.bm25(t, ["user:a"], "text", 10) == []
    ids = {i for i, _ in await index.bm25(t, ["user:b"], "text", 10)}
    assert ids == {old.chunk_id, new.chunk_id}
    await index.delete_other_versions(t, doc, new.version_id)
    assert [i for i, _ in await index.bm25(t, ["user:b"], "text", 10)] == [new.chunk_id]
    await index.delete_document(t, doc)
    assert await index.bm25(t, ["user:b"], "text", 10) == []


async def test_searching_before_anything_was_indexed_returns_nothing() -> None:
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            (await c.get(URL)).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("OpenSearch not reachable")
    never_created = OpenSearchIndex(URL, f"atlas-test-{uuid.uuid4().hex[:8]}", 4)
    t = uuid.uuid4()
    assert await never_created.bm25(t, ["user:a"], "anything", 5) == []
    assert await never_created.knn(t, ["user:a"], [1, 0, 0, 0], 5) == []


async def test_changes_apply_to_chunks_written_a_moment_ago() -> None:
    """Production indexes without forcing a refresh. A principal update that arrives right after
    the upsert must still reach those chunks, or the document would stay unreadable."""
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            (await c.get(URL)).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("OpenSearch not reachable")
    name = f"atlas-test-{uuid.uuid4().hex[:8]}"
    idx = OpenSearchIndex(URL, name, 4, refresh=False)
    await idx.ensure()
    try:
        t, doc = uuid.uuid4(), uuid.uuid4()
        ch = chunk(t, doc, [1, 0, 0, 0], ["user:a"], text="late arrival")
        await idx.upsert([ch])
        await idx.set_principals(t, doc, ["user:b"])  # immediately, no sleep
        async with httpx.AsyncClient(timeout=5) as c:
            await c.post(f"{URL}/{name}/_refresh")
        assert await idx.bm25(t, ["user:a"], "arrival", 5) == []
        assert [i for i, _ in await idx.bm25(t, ["user:b"], "arrival", 5)] == [ch.chunk_id]
        await idx.delete_document(t, doc)
        async with httpx.AsyncClient(timeout=5) as c:
            await c.post(f"{URL}/{name}/_refresh")
        assert await idx.bm25(t, ["user:b"], "arrival", 5) == []
    finally:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.delete(f"{URL}/{name}")


async def test_an_index_built_with_another_model_is_refused() -> None:
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            (await c.get(URL)).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("OpenSearch not reachable")
    name = f"atlas-test-{uuid.uuid4().hex[:8]}"
    try:
        await OpenSearchIndex(URL, name, 4, model_id="model-a").ensure()
        await OpenSearchIndex(URL, name, 4, model_id="model-a").ensure()  # same model is fine
        with pytest.raises(RuntimeError, match="model-a"):
            await OpenSearchIndex(URL, name, 4, model_id="model-b").ensure()
    finally:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.delete(f"{URL}/{name}")


async def test_identifiers_are_found_by_their_words(index) -> None:  # type: ignore[no-untyped-def]
    t = uuid.uuid4()
    snake = chunk(t, uuid.uuid4(), [1, 0, 0, 0], ["user:a"], text="session_timeout_minutes: 45")
    camel = chunk(t, uuid.uuid4(), [1, 0, 0, 0], ["user:a"], text="Set maxLoginAttempts to five")
    dotted = chunk(t, uuid.uuid4(), [1, 0, 0, 0], ["user:a"], text="flags.checkout_v2.owner")
    other = chunk(t, uuid.uuid4(), [1, 0, 0, 0], ["user:a"], text="nothing relevant here")
    await index.upsert([snake, camel, dotted, other])

    async def hits(q: str) -> set[uuid.UUID]:
        return {i for i, _ in await index.bm25(t, ["user:a"], q, 10)}

    assert snake.chunk_id in await hits("what is the session timeout in minutes")
    assert camel.chunk_id in await hits("maximum login attempts max login")
    assert dotted.chunk_id in await hits("who owns the checkout flag")
    # The whole identifier still matches itself, and unrelated text does not match.
    assert snake.chunk_id in await hits("session_timeout_minutes")
    assert other.chunk_id not in await hits("session timeout")


def test_in_memory_index_splits_identifiers_the_same_way() -> None:
    from atlas.ingestion.index import _words

    assert _words("session_timeout_minutes: 45") == ["session", "timeout", "minutes", "45"]
    assert _words("maxLoginAttempts") == ["max", "login", "attempts"]
    assert _words("flags.checkout_v2") == ["flags", "checkout", "v2"]
