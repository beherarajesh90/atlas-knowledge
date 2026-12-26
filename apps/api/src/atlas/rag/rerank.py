"""Optional reranking between search and the model. Off by default.

A cross-encoder reads the question and a passage together, which is slower than comparing two
vectors and usually orders them better. It is given only the hits that search already checked
against the caller's permissions, and it can only reorder them.
"""

import asyncio
import threading
from typing import TYPE_CHECKING, Any, Protocol

from atlas.config import Settings

if TYPE_CHECKING:
    from atlas.api.v1.search import Hit


class Reranker(Protocol):
    async def rerank(self, query: str, hits: "list[Hit]") -> "list[Hit]": ...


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
        self._slots = threading.BoundedSemaphore(concurrency)

    def _load(self) -> Any:
        with self._load_lock:
            if self._model is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._model = TextCrossEncoder(self.model_id, threads=self._threads)
            return self._model

    async def rerank(self, query: str, hits: "list[Hit]") -> "list[Hit]":
        if not hits:
            return []
        passages = ["\n".join(p for p in (h.document_title, h.section, h.text) if p) for h in hits]

        def run() -> list[float]:
            with self._slots:
                return [float(s) for s in self._load().rerank(query, passages)]

        scores = await asyncio.to_thread(run)
        order = sorted(range(len(hits)), key=lambda i: (-scores[i], i))
        return [hits[i] for i in order]


def make_reranker(settings: Settings) -> Reranker:
    if settings.reranker == "local":
        return CrossEncoderReranker(settings.reranker_model, threads=settings.embedding_threads)
    return NoopReranker()
