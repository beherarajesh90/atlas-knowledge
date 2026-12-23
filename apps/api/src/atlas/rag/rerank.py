"""Optional reranking between search and the model. The default keeps search's order.

A cross-encoder or hosted reranker would implement `rerank`; none is built yet, and the
evaluation shows no need for one on the current dataset.
"""

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from atlas.api.v1.search import Hit


class Reranker(Protocol):
    async def rerank(self, question: str, hits: "list[Hit]") -> "list[Hit]": ...


class NoopReranker:
    async def rerank(self, question: str, hits: "list[Hit]") -> "list[Hit]":
        return hits
