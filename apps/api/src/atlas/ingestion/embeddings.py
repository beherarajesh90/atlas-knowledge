"""Embedding providers behind one interface.

`fastembed` runs a small open model locally (ONNX, no GPU needed). `hash` is a deterministic
bag-of-words projection used by tests and CI, so they need no model download. The model id is
stored in the index mapping, and the index refuses a different model, so a change forces a
rebuild rather than mixing vector spaces.
"""

import asyncio
import hashlib
import math
import re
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
    def __init__(self, model_name: str, dimension: int) -> None:
        self.model_id = model_name
        self.dimension = dimension
        self._model: Any = None
        self._lock = asyncio.Lock()

    def _load(self) -> Any:
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(self.model_id)
        return self._model

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        def run() -> list[list[float]]:
            return [[float(x) for x in v] for v in self._load().embed(texts, batch_size=32)]

        return await asyncio.to_thread(run)

    async def embed_query(self, text: str) -> list[float]:
        def run() -> list[float]:
            return [float(x) for x in next(iter(self._load().query_embed([text])))]

        return await asyncio.to_thread(run)


def make_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "hash":
        return HashEmbedder(settings.embedding_dimension)
    return FastEmbedder(settings.embedding_model, settings.embedding_dimension)
