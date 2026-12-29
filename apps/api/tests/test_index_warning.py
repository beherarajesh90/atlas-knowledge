"""Readiness says when the search index is empty although there are documents to search."""

import pytest

from atlas import health
from atlas.config import get_settings
from atlas.ingestion.index import MemoryIndex
from helpers import add_member, make_workspace
from test_answers import doc_ready


@pytest.mark.parametrize(
    ("indexed", "documents", "expected"),
    [
        (False, True, ["search_index_empty"]),
        (False, False, []),
        (True, True, []),
    ],
)
async def test_the_warning_needs_an_empty_index_and_stored_documents(
    monkeypatch: pytest.MonkeyPatch, indexed: bool, documents: bool, expected: list[str]
) -> None:
    index = MemoryIndex()
    if indexed:
        index.docs = {1: None}  # type: ignore[dict-item]

    async def stored(_: object) -> bool:
        return documents

    monkeypatch.setattr(health, "make_index", lambda *_: index)
    monkeypatch.setattr(health, "has_documents", stored)
    assert await health.index_warnings(get_settings()) == expected


async def test_a_failing_check_warns_of_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("no engine")

    monkeypatch.setattr(health, "make_index", broken)
    assert await health.index_warnings(get_settings()) == []


async def test_the_database_query_finds_stored_documents(  # type: ignore[no-untyped-def]
    engine, runtime, actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real query, as the app role: nothing without documents, something with one."""
    monkeypatch.setattr(health, "create_async_engine", lambda *_, **__: engine)

    async def keep() -> None:
        return None

    monkeypatch.setattr(type(engine), "dispose", lambda self: keep())
    assert not await health.has_documents(get_settings())
    alice, emma = actor("alice"), actor("emma")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    org = {"tenant": tenant, "alice": alice, "kim": alice, "emma": emma}
    await doc_ready(engine, runtime, org, share_with=emma)
    assert await health.has_documents(get_settings())
