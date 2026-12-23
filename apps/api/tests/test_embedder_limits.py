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
