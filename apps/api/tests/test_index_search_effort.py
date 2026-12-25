"""More search effort must not change how many hits OpenSearch sends back."""

import uuid

from atlas.ingestion.index import OpenSearchIndex


async def test_effort_raises_the_candidates_and_leaves_the_page_size() -> None:
    index = OpenSearchIndex("http://unused", "chunks", 3)
    sent: list[dict] = []  # type: ignore[type-arg]

    async def record(body: dict) -> list:  # type: ignore[type-arg]
        sent.append(body)
        return []

    index._ids = record  # type: ignore[method-assign]
    tenant = uuid.uuid4()
    for effort in (None, 200, 4):
        index.tune_search(ef_search=effort)
        await index.knn(tenant, ["group:a"], [1.0, 0.0, 0.0], 10)
    assert [b["size"] for b in sent] == [10, 10, 10]
    assert [b["query"]["knn"]["embedding"]["k"] for b in sent] == [10, 200, 10]
