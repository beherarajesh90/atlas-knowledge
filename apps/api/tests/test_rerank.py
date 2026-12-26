"""The reranker reorders what the caller may already see. It never adds to it."""

import pytest

from atlas.api.v1.search import Hit
from atlas.config import Settings
from atlas.rag.rerank import CrossEncoderReranker, NoopReranker, combine, make_reranker
from test_rag_units import _hit


class FakeModel:
    """Scores a passage by how many words it shares with the question."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.seen = list(documents)
        words = set(query.lower().split())
        return [float(len(words & set(d.lower().split()))) for d in documents]


async def test_the_best_match_comes_first_and_nothing_is_added_or_lost() -> None:
    model = FakeModel()
    reranker = CrossEncoderReranker("fake", model=model)
    hits: list[Hit] = [
        _hit("parking is free"),
        _hit("annual leave is thirty days", title="leave"),
        _hit("the canteen opens at noon"),
    ]
    got = await reranker.rerank("how many days of annual leave", hits)
    assert {h.chunk_id for h in got} == {h.chunk_id for h in hits} and len(got) == 3
    assert got[0].chunk_id == hits[1].chunk_id  # second from search, first for the model
    # The model reads the title and heading with the text, so it can tell alike passages apart.
    assert model.seen[1].startswith("leave")


def test_a_tie_between_the_two_orders_goes_to_the_model_whatever_the_ids_are() -> None:
    assert combine([1, 0]) == [1, 0]
    assert combine([0, 1]) == [0, 1]
    # Search: 0 1 2. Model: 2 1 0. Positions 0 and 2 tie; the model prefers 2.
    assert combine([2, 1, 0]) == [2, 0, 1]


async def test_no_hits_does_not_load_the_model() -> None:
    assert await CrossEncoderReranker("not-a-model").rerank("anything", []) == []


def test_it_is_off_unless_asked_for() -> None:
    assert isinstance(make_reranker(Settings(_env_file=None)), NoopReranker)  # type: ignore[call-arg]
    on = Settings(_env_file=None, reranker="local")  # type: ignore[call-arg]
    assert isinstance(make_reranker(on), CrossEncoderReranker)


async def test_a_model_that_cannot_load_is_not_retried_by_every_question() -> None:
    tries = 0

    class Offline(CrossEncoderReranker):
        def _create(self):  # type: ignore[no-untyped-def]
            nonlocal tries
            tries += 1
            raise OSError("no network")

    reranker = Offline("offline")
    for _ in range(3):
        with pytest.raises((OSError, RuntimeError)):
            await reranker.rerank("q", [_hit("a passage")])
    assert tries == 1
