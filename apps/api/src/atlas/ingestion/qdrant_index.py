"""The search index on Qdrant: the same contract as `OpenSearchIndex`, over Qdrant's REST API.

One collection of chunks. Each point has a dense vector and a payload with `tenant_id`,
`principals` (who may read the document: user:<id>, group:<id>, workspace:<tenant>), the document
and version ids, the passage text and its heading. Every query filters on the tenant and on any of
the caller's principals inside the search itself, so a restricted caller still gets a full page.
Postgres is rechecked before anything is returned, so an index that lags can hide results but
cannot reveal them.

Keyword search is Qdrant's own BM25 over a full-text index with the `code` tokenizer (Qdrant
1.20 and later), which splits identifiers such as session_timeout_minutes or maxLoginAttempts at
underscores and case changes as the OpenSearch analyzer does. The heading is a second full-text
field. OpenSearch ranks a chunk by its best field with the heading's score multiplied by 1.5, so
the two fields are searched in one batch request and combined the same way.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

import httpx
import structlog

from atlas.ingestion._http import LoopClients, _Shared
from atlas.ingestion.index import IndexedChunk, _raise_for_status

log = structlog.get_logger()

# Bump when the keyword settings change. An older collection keeps working but needs a rebuild.
TEXT_ANALYSIS = "qdrant-code-1"
HEADING_BOOST = 1.5
DENSE = "dense"
SETUP_ATTEMPTS = 8
SETUP_PAUSE_SECONDS = 0.25  # times the attempt number: about 7 seconds in all


# How widely the graph is searched when documents are left out. The nearest passages are often the
# left-out ones (an old version says the same things), and at the usual width recall on the
# 100,000-passage benchmark fell to 0.93.
EF_SEARCH_EXCLUDING = 256


@dataclass(frozen=True)
class QdrantSettings:
    """What the benchmark varies. The defaults are what measured well (ADR 0019)."""

    m: int = 16
    ef_construct: int = 200
    payload_m: int | None = None
    full_scan_threshold: int | None = None
    ef_search: int | None = 100
    # Without ACORN, a caller who can see a clustered quarter of the documents got only about 6
    # of the true 10 nearest passages.
    acorn: bool = True
    exact: bool = (
        False  # a full scan instead of the graph: the baseline the graph is judged against
    )
    quantization: str | None = None  # None, "scalar" or "binary"
    rescore: bool = True
    oversampling: float = 2.0
    on_disk_vectors: bool = False
    # A search limited to some documents scans them instead of walking the graph. A scope can leave
    # out everything near the question, and the graph then loses results (ADR 0026).
    scan_scoped: bool = True
    # Kilobytes of vectors a segment needs before Qdrant builds a graph for it (default 10,000).
    indexing_threshold: int | None = None


def _match_tenant(
    tenant_id: uuid.UUID,
    principals: list[str],
    documents: list[uuid.UUID] | None = None,
    without: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    must: list[dict[str, Any]] = [
        {"key": "tenant_id", "match": {"value": str(tenant_id)}},
        {"key": "principals", "match": {"any": principals}},
    ]
    if documents is not None:
        must.append({"key": "document_id", "match": {"any": [str(d) for d in documents]}})
    if not without:
        return {"must": must}
    left_out = {"key": "document_id", "match": {"any": [str(d) for d in without]}}
    return {"must": must, "must_not": [left_out]}


async def _settled(send: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response:
    """For setting a collection up. Every process does it at start, and Qdrant answers 500 while
    another one is in the middle of creating the collection, so a server error is tried again."""
    for attempt in range(1, SETUP_ATTEMPTS):
        response = await send()
        if response.status_code < 500:
            return response
        log.info("search_index_starting", status=response.status_code, attempt=attempt)
        await asyncio.sleep(SETUP_PAUSE_SECONDS * attempt)
    return await send()


class QdrantIndex:
    def __init__(
        self,
        url: str,
        name: str,
        dimension: int,
        *,
        model_id: str = "",
        settings: QdrantSettings | None = None,
        api_key: str = "",
    ) -> None:
        self._name = name
        self._dim = dimension
        self._model_id = model_id
        self._cfg = settings or QdrantSettings()
        self._ready = False
        self._pool = LoopClients(url, headers={"api-key": api_key} if api_key else None)

    def _client(self) -> _Shared:
        return self._pool.client()

    def tune_search(self, **changes: Any) -> None:
        """Change the query-time settings (search effort, ACORN, rescoring) between runs."""
        self._cfg = replace(self._cfg, **changes)

    def _collection_body(self) -> dict[str, Any]:
        cfg = self._cfg
        dense: dict[str, Any] = {
            "size": self._dim,
            "distance": "Cosine",
            "hnsw_config": {"m": cfg.m, "ef_construct": cfg.ef_construct},
            "on_disk": cfg.on_disk_vectors,
        }
        if cfg.full_scan_threshold is not None:
            dense["hnsw_config"]["full_scan_threshold"] = cfg.full_scan_threshold
        if cfg.payload_m is not None:
            dense["hnsw_config"]["payload_m"] = cfg.payload_m
        body: dict[str, Any] = {
            "vectors": {DENSE: dense},
            # The embedding model is part of the collection: vectors from two models in one
            # collection would be compared as if they meant the same thing.
            "metadata": {"embedding_model": self._model_id, "text_analysis": TEXT_ANALYSIS},
        }
        if cfg.indexing_threshold is not None:
            body["optimizers_config"] = {"indexing_threshold": cfg.indexing_threshold}
        if cfg.quantization == "scalar":
            body["quantization_config"] = {"scalar": {"type": "int8", "quantile": 0.99}}
        elif cfg.quantization == "binary":
            body["quantization_config"] = {"binary": {}}
        return body

    async def _create_payload_indexes(self, c: httpx.AsyncClient, have: set[str]) -> None:
        """Before any point is written: the graph only gains filter-aware links when it is built
        after the indexes exist. Document and version are looked up by delete and update requests,
        not by search, so they get an index but no extra graph links."""
        text_schema = {
            "type": "text",
            "tokenizer": "code",
            "lowercase": True,
            "scoring": {"type": "bm25"},
        }
        indexes: list[tuple[str, dict[str, Any]]] = [
            ("tenant_id", {"type": "keyword", "is_tenant": True}),
            ("principals", {"type": "keyword"}),
            ("document_id", {"type": "keyword", "enable_hnsw": False}),
            ("version_id", {"type": "keyword", "enable_hnsw": False}),
            ("text", text_schema),
            ("section", text_schema),
        ]
        for field, schema in indexes:
            if field in have:
                continue
            put = partial(
                c.put,
                f"/collections/{self._name}/index",
                params={"wait": "true"},
                json={"field_name": field, "field_schema": schema},
            )
            _raise_for_status(await _settled(put))

    async def ensure(self) -> None:
        if self._ready:
            return
        async with self._client() as c:
            read = partial(c.get, f"/collections/{self._name}")
            r = await _settled(read)
            if r.status_code == 404:
                made = await c.put(f"/collections/{self._name}", json=self._collection_body())
                if made.status_code >= 400 and "already exists" not in made.text:
                    _raise_for_status(made)
                r = await _settled(read)
            _raise_for_status(r)
            info = r.json()["result"]
            meta = info["config"].get("metadata") or {}
            if self._model_id and meta.get("embedding_model") != self._model_id:
                raise RuntimeError(
                    f"index {self._name} holds vectors from {meta.get('embedding_model')!r}, "
                    f"not {self._model_id!r}. Use a new index name and re-ingest."
                )
            if meta.get("text_analysis") != TEXT_ANALYSIS:
                log.warning(
                    "index_text_analysis_outdated",
                    index=self._name,
                    fix="python -m atlas.reindex --wipe",
                )
            # Checked every time, not only by whoever made the collection: that process can stop
            # before it gets here, and another one can start writing while it is still at work.
            have = set(info.get("payload_schema") or {})
            await self._create_payload_indexes(c, have)
        self._ready = True

    async def is_empty(self) -> bool:
        async with self._client() as c:
            count = partial(
                c.post, f"/collections/{self._name}/points/count", json={"exact": False}
            )
            r = await _settled(count)
            if r.status_code == 404:
                return True
            _raise_for_status(r)
        return int(r.json()["result"]["count"]) == 0

    async def drop(self) -> None:
        """Delete the whole collection. It is derived data, rebuilt by `python -m atlas.reindex`."""
        async with self._client() as c:
            r = await c.delete(f"/collections/{self._name}")
            if r.status_code not in (200, 404):
                _raise_for_status(r)
        self._ready = False

    async def upsert(self, chunks: list[IndexedChunk]) -> None:
        if not chunks:
            return
        points = [
            {
                "id": str(ch.chunk_id),
                "vector": {DENSE: ch.embedding},
                "payload": {
                    "tenant_id": str(ch.tenant_id),
                    "document_id": str(ch.document_id),
                    "version_id": str(ch.version_id),
                    "ordinal": ch.ordinal,
                    "text": ch.text,
                    "section": ch.section or "",
                    "principals": ch.principals,
                },
            }
            for ch in chunks
        ]
        async with self._client() as c:
            # wait=true: the points are searchable when this returns, as the outbox expects.
            _raise_for_status(
                await c.put(
                    f"/collections/{self._name}/points",
                    params={"wait": "true"},
                    json={"points": points},
                )
            )

    async def _delete(self, flt: dict[str, Any]) -> None:
        async with self._client() as c:
            r = await c.post(
                f"/collections/{self._name}/points/delete",
                params={"wait": "true"},
                json={"filter": flt},
            )
            if r.status_code == 404:
                return  # nothing was ever indexed
            _raise_for_status(r)

    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version: uuid.UUID
    ) -> None:
        await self._delete(
            {
                "must": [
                    {"key": "tenant_id", "match": {"value": str(tenant_id)}},
                    {"key": "document_id", "match": {"value": str(document_id)}},
                ],
                "must_not": [{"key": "version_id", "match": {"value": str(keep_version)}}],
            }
        )

    async def delete_unlisted(
        self, tenant_id: uuid.UUID, version_id: uuid.UUID, keep: list[uuid.UUID]
    ) -> None:
        await self._delete(
            {
                "must": [
                    {"key": "tenant_id", "match": {"value": str(tenant_id)}},
                    {"key": "version_id", "match": {"value": str(version_id)}},
                ],
                "must_not": [{"has_id": [str(k) for k in keep]}],
            }
        )

    async def count_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> int:
        flt = {
            "must": [
                {"key": "tenant_id", "match": {"value": str(tenant_id)}},
                {"key": "document_id", "match": {"value": str(document_id)}},
            ]
        }
        async with self._client() as c:
            r = await c.post(
                f"/collections/{self._name}/points/count", json={"filter": flt, "exact": True}
            )
            if r.status_code == 404:
                return 0  # nothing was ever indexed
            _raise_for_status(r)
            return int(r.json()["result"]["count"])

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._delete(
            {
                "must": [
                    {"key": "tenant_id", "match": {"value": str(tenant_id)}},
                    {"key": "document_id", "match": {"value": str(document_id)}},
                ]
            }
        )

    async def set_principals(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, principals: list[str]
    ) -> None:
        async with self._client() as c:
            r = await c.post(
                f"/collections/{self._name}/points/payload",
                params={"wait": "true"},
                json={
                    "payload": {"principals": principals},
                    "filter": {
                        "must": [
                            {"key": "tenant_id", "match": {"value": str(tenant_id)}},
                            {"key": "document_id", "match": {"value": str(document_id)}},
                        ]
                    },
                },
            )
            if r.status_code == 404:
                return
            _raise_for_status(r)

    async def bm25(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        query: str,
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        if not principals or not query.strip() or (documents is not None and not documents):
            return []
        flt = _match_tenant(tenant_id, principals, documents, without)

        def search(field: str) -> dict[str, Any]:
            return {
                "query": {"text": {"query": query, "scoring": {"bm25": {"k": 1.2, "b": 0.75}}}},
                "using": field,
                "filter": flt,
                "limit": k,
            }

        async with self._client() as c:
            r = await c.post(
                f"/collections/{self._name}/points/query/batch",
                json={"searches": [search("text"), search("section")]},
            )
            if r.status_code == 404:
                return []  # nothing has been ingested yet
            _raise_for_status(r)
        best: dict[str, float] = {}
        for boost, part in zip((1.0, HEADING_BOOST), r.json()["result"], strict=True):
            for hit in part["points"]:
                score = float(hit["score"]) * boost
                if score > best.get(hit["id"], 0.0):
                    best[hit["id"]] = score
        ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))[:k]
        return [(uuid.UUID(i), s) for i, s in ranked]

    def _search_params(self, scoped: bool = False, excluding: bool = False) -> dict[str, Any]:
        cfg = self._cfg
        params: dict[str, Any] = {}
        if cfg.ef_search is not None:
            wider = EF_SEARCH_EXCLUDING if excluding else 0
            params["hnsw_ef"] = max(cfg.ef_search, wider)
        if cfg.acorn:
            params["acorn"] = {"enable": True}
        if cfg.exact or (scoped and cfg.scan_scoped):
            params["exact"] = True
        if cfg.quantization:
            params["quantization"] = {"rescore": cfg.rescore, "oversampling": cfg.oversampling}
        return params

    async def knn(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        vector: list[float],
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        """Scores are cosine similarity mapped to 0..1, as OpenSearch's cosinesimil does."""
        if not principals or not any(vector) or (documents is not None and not documents):
            return []  # nobody or nothing to match, or a zero vector, which has no direction
        body: dict[str, Any] = {
            "query": vector,
            "using": DENSE,
            "filter": _match_tenant(tenant_id, principals, documents, without),
            "limit": k,
        }
        params = self._search_params(scoped=documents is not None, excluding=bool(without))
        if params:
            body["params"] = params
        async with self._client() as c:
            r = await c.post(f"/collections/{self._name}/points/query", json=body)
            if r.status_code == 404:
                return []
            _raise_for_status(r)
        return [
            (uuid.UUID(h["id"]), (1.0 + float(h["score"])) / 2.0)
            for h in r.json()["result"]["points"]
        ]
