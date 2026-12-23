"""Embedding providers behind one interface.

`fastembed` runs a small open model locally (ONNX, no GPU needed). `hash` is a deterministic
bag-of-words projection used by tests and CI, so they need no model download. The model id is
stored in the index mapping, and the index refuses a different model, so a change forces a
rebuild rather than mixing vector spaces.
"""

import asyncio
import contextlib
import hashlib
import math
import re
import threading
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any, Protocol

from atlas.config import Settings


class Embedder(Protocol):
    model_id: str
    dimension: int

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    async def embed_query(self, text: str) -> list[float]: ...


class HashEmbedder:
    def __init__(self, dimension: int) -> None:
        self.dimension = dimension
        self.model_id = f"hash-{dimension}"

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dimension
        for tok in re.findall(r"\w+", text.lower()):
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
            v[h % self.dimension] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class FastEmbedder:
    """Runs the model in worker threads, a few at a time.

    Under load an unlimited number of simultaneous calls each start a full set of math threads,
    which fight for the same cores and make every call slower, so the number running at once and
    the threads each may use are both capped. Repeated query texts are answered from a small
    cache: the vector depends only on the text, never on who asked.
    """

    def __init__(
        self,
        model_name: str,
        dimension: int,
        *,
        threads: int = 2,
        concurrency: int = 4,
        cache_size: int = 512,
    ) -> None:
        self.model_id = model_name
        self.dimension = dimension
        self._threads = threads
        self._model: Any = None
        self._load_lock = threading.Lock()
        # A thread-safe counter polled without blocking. An asyncio.Semaphore belongs to one event
        # loop, and the worker runs every job in a new loop on several threads at once.
        self._slots = threading.BoundedSemaphore(concurrency)
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._cache_size = cache_size

    def _load(self) -> Any:
        with self._load_lock:
            if self._model is None:
                from fastembed import TextEmbedding

                self._model = TextEmbedding(self.model_id, threads=self._threads)
            return self._model

    @contextlib.asynccontextmanager
    async def _slot(self) -> AsyncIterator[None]:
        while not self._slots.acquire(blocking=False):  # noqa: ASYNC110 - no loop-free event
            await asyncio.sleep(0.005)
        try:
            yield
        finally:
            self._slots.release()

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        def run() -> list[list[float]]:
            return [[float(x) for x in v] for v in self._load().embed(texts, batch_size=32)]

        async with self._slot():
            return await asyncio.to_thread(run)

    async def embed_query(self, text: str) -> list[float]:
        key = text.strip()
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.move_to_end(key)
            return hit

        def run() -> list[float]:
            return [float(x) for x in next(iter(self._load().query_embed([text])))]

        async with self._slot():
            vector = await asyncio.to_thread(run)
        self._cache[key] = vector
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return vector


def make_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "hash":
        return HashEmbedder(settings.embedding_dimension)
    return FastEmbedder(
        settings.embedding_model,
        settings.embedding_dimension,
        threads=settings.embedding_threads,
        concurrency=settings.embedding_concurrency,
    )
