"""Optional reranking between search and the model. Off by default.

A cross-encoder reads the question and a passage together, which is slower than comparing two
vectors. Its order is combined with search's order by reciprocal rank fusion: on its own it moved
some results search had right below the cut. It is given only the hits that search already checked
against the caller's permissions, and it can only reorder them.
"""

import asyncio
import contextlib
import threading
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, Protocol

from atlas.config import Settings

if TYPE_CHECKING:
    from atlas.api.v1.search import Hit


class Reranker(Protocol):
    async def rerank(self, query: str, hits: "list[Hit]") -> "list[Hit]": ...


RRF_K = 60
RETRY_LOAD_SECONDS = 300.0


def combine(by_model: list[int]) -> list[int]:
    """Search's order (the positions 0, 1, 2...) fused with the model's order of the same hits.

    `by_model` lists search positions, best first. Two hits that swap places tie exactly, and the
    model's order settles it, so the result never depends on ids."""
    model_rank = {position: rank for rank, position in enumerate(by_model)}

    def key(position: int) -> tuple[float, int]:
        score = 1 / (RRF_K + position + 1) + 1 / (RRF_K + model_rank[position] + 1)
        return (-score, model_rank[position])

    return sorted(range(len(by_model)), key=key)


class NoopReranker:
    async def rerank(self, query: str, hits: "list[Hit]") -> "list[Hit]":
        return hits


class CrossEncoderReranker:
    """A small local model (ONNX, CPU), loaded on first use."""

    def __init__(
        self, model_name: str, *, threads: int = 2, concurrency: int = 2, model: Any = None
    ) -> None:
        self.model_id = model_name
        self._threads = threads
        self._model = model
        self._load_lock = threading.Lock()
        self._failed_at: float | None = None
        self._slots = threading.BoundedSemaphore(concurrency)

    def _load(self) -> Any:
        with self._load_lock:
            if self._model is None:
                # A download that failed is not tried again by every question that follows.
                if self._failed_at and time.monotonic() - self._failed_at < RETRY_LOAD_SECONDS:
                    raise RuntimeError("The reranker model could not be loaded a moment ago.")
                try:
                    self._model = self._create()
                except Exception:
                    self._failed_at = time.monotonic()
                    raise
            return self._model

    def _create(self) -> Any:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        return TextCrossEncoder(self.model_id, threads=self._threads)

    @contextlib.asynccontextmanager
    async def _slot(self) -> AsyncIterator[None]:
        # Waiting here, and not inside the worker thread, leaves threads free for embedding.
        while not self._slots.acquire(blocking=False):  # noqa: ASYNC110 - no loop-free event
            await asyncio.sleep(0.005)
        try:
            yield
        finally:
            self._slots.release()

    async def rerank(self, query: str, hits: "list[Hit]") -> "list[Hit]":
        if not hits:
            return []
        passages = ["\n".join(p for p in (h.document_title, h.section, h.text) if p) for h in hits]

        def run() -> list[float]:
            return [float(s) for s in self._load().rerank(query, passages)]

        async with self._slot():
            scores = await asyncio.to_thread(run)
        by_model = sorted(range(len(hits)), key=lambda i: (-scores[i], i))
        return [hits[i] for i in combine(by_model)]


def make_reranker(settings: Settings) -> Reranker:
    if settings.reranker == "local":
        return CrossEncoderReranker(settings.reranker_model, threads=settings.embedding_threads)
    return NoopReranker()
