"""OpenSearch-specific behaviour. What every backend must do is in test_index_contract.py.

Runs against a real OpenSearch. Skipped when none is reachable, unless the URL is set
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


def test_in_memory_index_splits_identifiers_the_same_way() -> None:
    from atlas.ingestion.index import _words

    assert _words("session_timeout_minutes: 45") == ["session", "timeout", "minutes", "45"]
    assert _words("maxLoginAttempts") == ["max", "login", "attempts"]
    assert _words("flags.checkout_v2") == ["flags", "checkout", "v2"]
