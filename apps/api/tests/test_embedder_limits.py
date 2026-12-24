"""The real embedder caps simultaneous calls and caches query vectors (model replaced by a fake)."""

import asyncio
import threading

from atlas.ingestion.embeddings import FastEmbedder


class FakeModel:
    def __init__(self) -> None:
        self.calls = 0
        self.running = 0
        self.peak = 0
        self.lock = threading.Lock()

    def query_embed(self, texts: list[str]) -> list[list[float]]:
        with self.lock:
            self.calls += 1
            self.running += 1
            self.peak = max(self.peak, self.running)
        threading.Event().wait(0.05)
        with self.lock:
            self.running -= 1
        return [[float(len(texts[0]))] * 3]


def make(model: FakeModel, **kw: int) -> FastEmbedder:
    e = FastEmbedder("fake", 3, **kw)
    e._model = model  # skips the download
    return e


async def test_same_query_is_embedded_once() -> None:
    model = FakeModel()
    e = make(model)
    first = await e.embed_query("annual leave")
    second = await e.embed_query("  annual leave ")
    assert first == second
    assert model.calls == 1


async def test_simultaneous_calls_are_capped() -> None:
    model = FakeModel()
    e = make(model, concurrency=2)
    await asyncio.gather(*(e.embed_query(f"question number {i}") for i in range(12)))
    assert model.calls == 12
    assert model.peak <= 2


async def test_cache_stays_small() -> None:
    model = FakeModel()
    e = make(model, cache_size=3)
    for i in range(8):
        await e.embed_query(f"q{i}")
    assert len(e._cache) == 3


def test_one_embedder_works_from_many_event_loops_at_once() -> None:
    # The worker makes a new event loop per job, on several threads, sharing one embedder.
    model = FakeModel()
    e = make(model, concurrency=1)  # forces the jobs to wait for each other
    errors: list[BaseException] = []

    def job(i: int) -> None:
        try:
            for j in range(5):
                asyncio.run(e.embed_query(f"job {i} question {j}"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=job, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert model.calls == 20
    assert model.peak == 1


def test_search_connections_of_finished_event_loops_are_dropped() -> None:
    from atlas.ingestion.index import OpenSearchIndex

    index = OpenSearchIndex("http://localhost:1", "t", 3)

    async def use() -> None:
        index._client()

    for _ in range(5):  # five jobs, five loops, one after another
        asyncio.run(use())
    asyncio.run(use())
    assert len(index._pool._clients) == 1
