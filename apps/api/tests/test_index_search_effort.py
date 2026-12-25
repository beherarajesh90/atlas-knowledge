"""More search effort must not change how many hits OpenSearch sends back."""

import uuid

import httpx
import pytest

from atlas.ingestion.index import OpenSearchIndex


async def test_effort_raises_the_candidates_and_leaves_the_page_size() -> None:
    index = OpenSearchIndex("http://unused", "chunks", 3)
    sent: list[dict] = []  # type: ignore[type-arg]

    async def record(body: dict) -> list:  # type: ignore[type-arg]
        sent.append(body)
        return []

    index._ids = record  # type: ignore[method-assign]
    tenant = uuid.uuid4()
    for effort in (None, 400, 4):
        index.tune_search(ef_search=effort)
        await index.knn(tenant, ["group:a"], [1.0, 0.0, 0.0], 10)
    assert [b["size"] for b in sent] == [10, 10, 10]
    assert [b["query"]["knn"]["embedding"]["k"] for b in sent] == [200, 400, 10]


class _Answers:
    """A stand-in client: refreshes succeed, the by-query call answers what it is told to."""

    def __init__(self, statuses: list[int]) -> None:
        self.statuses = statuses
        self.by_query = 0

    async def __aenter__(self) -> "_Answers":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def post(self, path: str, **_: object) -> httpx.Response:
        status = 200
        if "_by_query" in path:
            status = self.statuses[min(self.by_query, len(self.statuses) - 1)]
            self.by_query += 1
        return httpx.Response(status, json={}, request=httpx.Request("POST", "http://unused"))

    async def get(self, path: str, **_: object) -> httpx.Response:
        return httpx.Response(200, json={}, request=httpx.Request("GET", "http://unused"))


@pytest.mark.parametrize(("statuses", "calls", "fails"), [([503, 200], 2, False), ([503], 3, True)])
async def test_a_503_on_a_permission_change_is_retried_a_few_times(
    monkeypatch: pytest.MonkeyPatch, statuses: list[int], calls: int, fails: bool
) -> None:
    index = OpenSearchIndex("http://unused", "chunks", 3)
    server = _Answers(statuses)
    monkeypatch.setattr(index, "_client", lambda: server)

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr("atlas.ingestion.index.asyncio.sleep", no_wait)
    change = index.set_principals(uuid.uuid4(), uuid.uuid4(), ["group:a"])
    if fails:
        with pytest.raises(httpx.HTTPStatusError):
            await change
    else:
        await change
    assert server.by_query == calls
