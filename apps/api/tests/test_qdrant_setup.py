"""Qdrant as the default engine: the API key, and a collection that was left half set up."""

import uuid
from functools import partial
from typing import Any

import httpx
import pytest

from atlas import health
from atlas.config import Settings
from atlas.ingestion import qdrant_index
from atlas.ingestion._http import _Shared
from atlas.ingestion.qdrant_index import TEXT_ANALYSIS, QdrantIndex
from atlas.ingestion.runtime import make_index
from test_index_contract import QDRANT_URL, _reachable

FIELDS = {"tenant_id", "principals", "document_id", "version_id", "text", "section"}


def test_a_new_install_uses_qdrant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ATLAS_SEARCH_BACKEND", raising=False)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.search_backend == "qdrant"
    assert isinstance(make_index(settings, "m"), QdrantIndex)


@pytest.mark.parametrize(("key", "sent"), [("", None), ("k-123", "k-123")])
async def test_the_index_sends_the_configured_key(key: str, sent: str | None) -> None:
    settings = Settings(_env_file=None, qdrant_api_key=key)  # type: ignore[call-arg]
    index = make_index(settings, "m")
    assert isinstance(index, QdrantIndex)
    async with index._client() as c:
        assert c.headers.get("api-key") == sent


@pytest.mark.parametrize(("key", "ready"), [("right", True), ("wrong", False), ("", False)])
async def test_readiness_needs_the_right_key(
    monkeypatch: pytest.MonkeyPatch, key: str, ready: bool
) -> None:
    """Qdrant answers /readyz without a key, so readiness has to ask for something protected."""

    def qdrant(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz" or request.headers.get("api-key") == "right":
            return httpx.Response(200, json={"result": {}})
        return httpx.Response(401)

    monkeypatch.setattr(
        health.httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(qdrant)),
    )
    settings = Settings(_env_file=None, qdrant_api_key=key)  # type: ignore[call-arg]
    if ready:
        await health.check_qdrant(settings)
    else:
        with pytest.raises(httpx.HTTPStatusError):
            await health.check_qdrant(settings)


async def test_missing_payload_indexes_are_created() -> None:
    """The process that made the collection can stop before it has made the indexes."""
    await _reachable(QDRANT_URL, "ATLAS_TEST_QDRANT_URL", "Qdrant")
    name = f"atlas-test-{uuid.uuid4().hex[:8]}"
    index = QdrantIndex(QDRANT_URL, name, 4)
    async with httpx.AsyncClient(base_url=QDRANT_URL, timeout=10) as c:
        made = await c.put(f"/collections/{name}", json=index._collection_body())
        made.raise_for_status()
        try:
            await index.ensure()
            info: dict[str, Any] = (await c.get(f"/collections/{name}")).json()["result"]
            assert set(info["payload_schema"]) == FIELDS
        finally:
            await index.drop()


@pytest.mark.parametrize(("failures", "works"), [(3, True), (50, False)])
async def test_a_collection_still_being_made_is_waited_for(
    monkeypatch: pytest.MonkeyPatch, failures: int, works: bool
) -> None:
    """Every process calls `ensure` at start. Qdrant answers 500 to a read of a collection that
    another of them is creating at that moment."""
    left = failures

    def qdrant(request: httpx.Request) -> httpx.Response:
        nonlocal left
        if request.method == "GET" and left:
            left -= 1
            return httpx.Response(500, json={"status": {"error": "0 of 0 read operations failed"}})
        info = {"config": {"metadata": {"text_analysis": TEXT_ANALYSIS}}}
        return httpx.Response(
            200, json={"result": info | {"payload_schema": dict.fromkeys(FIELDS)}}
        )

    monkeypatch.setattr(qdrant_index, "SETUP_PAUSE_SECONDS", 0.001)
    index = QdrantIndex("http://qdrant", "chunks", 4)
    client = httpx.AsyncClient(base_url="http://qdrant", transport=httpx.MockTransport(qdrant))
    monkeypatch.setattr(index, "_client", lambda: _Shared(client))
    if works:
        await index.ensure()
    else:
        with pytest.raises(httpx.HTTPStatusError):
            await index.ensure()
