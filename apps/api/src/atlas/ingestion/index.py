"""Search index: one OpenSearch index of chunks, filtered by tenant and principals.

Each chunk carries `principals` (who may read its document: user:<id>, group:<id>,
workspace:<tenant>). Queries filter on tenant and the caller's principals inside the search
request, so a restricted caller still gets a full page of permitted results. The index is a
prefilter only: Postgres is rechecked before anything is returned, so a lagging index can hide
results but cannot reveal them.
"""

import asyncio
import json
import math
import re
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import structlog

from atlas.ingestion._http import LoopClients, _Shared

log = structlog.get_logger()

# Bump when the text analyzer changes. An older index keeps working but needs a rebuild.
TEXT_ANALYSIS = "words-1"


def _words(text: str) -> list[str]:
    """Words the way the OpenSearch analyzer sees them: identifiers split at underscores, dots,
    digits-to-letters changes aside, and camel case. Used by the in-memory test index."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [w.lower() for w in re.findall(r"[^\W_]+", spaced)]


@dataclass(frozen=True)
class IndexedChunk:
    chunk_id: uuid.UUID
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    ordinal: int
    text: str
    section: str | None
    principals: list[str]
    embedding: list[float]


class SearchIndex(Protocol):
    async def ensure(self) -> None: ...
    async def is_empty(self) -> bool: ...
    async def upsert(self, chunks: list[IndexedChunk]) -> None: ...
    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version: uuid.UUID
    ) -> None: ...
    async def delete_unlisted(
        self, tenant_id: uuid.UUID, version_id: uuid.UUID, keep: list[uuid.UUID]
    ) -> None:
        """Remove entries of this version that are not in `keep`: leftovers of an earlier run."""
        ...

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...
    async def count_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> int: ...
    async def set_principals(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, principals: list[str]
    ) -> None: ...
    # `documents` limits a search to those documents, on top of the principals. None means no
    # limit. An empty list finds nothing, so a scope that resolves to nothing cannot widen.
    # `without` leaves documents out, on top of both.
    async def bm25(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        query: str,
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]: ...
    async def knn(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        vector: list[float],
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]: ...


def _filter(
    tenant_id: uuid.UUID,
    principals: list[str],
    documents: list[uuid.UUID] | None = None,
    without: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    clauses: list[dict[str, Any]] = [
        {"term": {"tenant_id": str(tenant_id)}},
        {"terms": {"principals": principals}},
    ]
    if documents is not None:
        clauses.append({"terms": {"document_id": [str(d) for d in documents]}})
    if without:
        left_out = {"terms": {"document_id": [str(d) for d in without]}}
        clauses.append({"bool": {"must_not": [left_out]}})
    return {"bool": {"filter": clauses}}


def _raise_for_status(r: httpx.Response) -> None:
    """Like `raise_for_status`, but the reason the server gave is logged first.

    OpenSearch explains a failure in the response body (which shard, which error). The status
    line alone, such as a bare 503, is not enough to find the cause.
    """
    if r.is_error:
        log.warning(
            "search_index_error",
            status=r.status_code,
            method=r.request.method,
            path=r.request.url.path,
            body=r.text[:2000],
        )
    r.raise_for_status()


# Measured on 100,000 chunks (ADR 0019). OpenSearch's own defaults (m=16, ef_construction=100, a
# search effort of 100) found about 8 of the true 10 nearest passages when everything was visible;
# these found at least 9.7 at every visibility level tried.
HNSW = {"m": 32, "ef_construction": 200}
EF_SEARCH = 200
# A permission change or a delete is tried this many times when OpenSearch answers 503.
BY_QUERY_ATTEMPTS = 3


class OpenSearchIndex:
    def __init__(
        self,
        url: str,
        name: str,
        dimension: int,
        *,
        refresh: bool = False,
        model_id: str = "",
        hnsw: dict[str, Any] | None = None,
        scan_scoped: bool = True,
    ) -> None:
        # A search limited to some documents scores every passage in them instead of walking the
        # graph, which loses results when a scope leaves out what is near the question (ADR 0026).
        self._scan_scoped = scan_scoped
        # Method parameters of the HNSW graph (m, ef_construction, an encoder). The benchmark
        # varies them; None means the values above.
        self._hnsw = HNSW if hnsw is None else hnsw
        self._ef_search = EF_SEARCH
        self._model_id = model_id
        self._url = url.rstrip("/")
        self._name = name
        self._dim = dimension
        self._refresh = "true" if refresh else "false"
        self._ready = False
        self._pool = LoopClients(self._url)

    def _client(self) -> _Shared:
        return self._pool.client()

    async def ensure(self) -> None:
        if self._ready:
            return
        body = {
            "settings": {
                "index": {
                    "knn": True,
                    "number_of_shards": 1,
                    "number_of_replicas": 0,
                    # With derived source (the k-NN default) vectors are rebuilt from segment
                    # files when a document is read. A merge can close the file mid-read, and
                    # then _update_by_query answers 503. Keeping them in the source avoids that.
                    "knn.derived_source.enabled": False,
                },
                # Identifiers such as session_timeout_minutes, checkout_v2 or OpenSearch are split
                # into words as well as kept whole, so a question in plain words finds them.
                "analysis": {
                    "filter": {
                        "atlas_words": {
                            "type": "word_delimiter_graph",
                            "preserve_original": True,
                            "split_on_numerics": False,
                        }
                    },
                    "analyzer": {
                        "atlas_index": {
                            "tokenizer": "standard",
                            "filter": ["atlas_words", "lowercase", "flatten_graph"],
                        },
                        "atlas_search": {
                            "tokenizer": "standard",
                            "filter": ["atlas_words", "lowercase"],
                        },
                    },
                },
            },
            "mappings": {
                # The embedding model is part of the index: vectors from two models in one
                # index would be compared as if they meant the same thing.
                "_meta": {"embedding_model": self._model_id, "text_analysis": TEXT_ANALYSIS},
                "properties": {
                    "tenant_id": {"type": "keyword"},
                    "document_id": {"type": "keyword"},
                    "version_id": {"type": "keyword"},
                    "ordinal": {"type": "integer"},
                    "text": {
                        "type": "text",
                        "analyzer": "atlas_index",
                        "search_analyzer": "atlas_search",
                    },
                    "section": {
                        "type": "text",
                        "analyzer": "atlas_index",
                        "search_analyzer": "atlas_search",
                    },
                    "principals": {"type": "keyword"},
                    "embedding": {
                        "type": "knn_vector",
                        "dimension": self._dim,
                        "method": {
                            "name": "hnsw",
                            "space_type": "cosinesimil",
                            "engine": "lucene",
                            "parameters": self._hnsw,
                        },
                    },
                },
            },
        }
        async with self._client() as c:
            r = await c.put(f"/{self._name}", json=body)
            if r.status_code >= 400:
                if "resource_already_exists" not in r.text:
                    _raise_for_status(r)
                existing = (await c.get(f"/{self._name}/_mapping")).json()
                meta = existing[self._name]["mappings"].get("_meta", {})
                if self._model_id and meta.get("embedding_model") != self._model_id:
                    raise RuntimeError(
                        f"index {self._name} holds vectors from {meta.get('embedding_model')!r}, "
                        f"not {self._model_id!r}. Use a new index name and re-ingest."
                    )
                if meta.get("text_analysis") != TEXT_ANALYSIS:
                    # Search still works, only without splitting identifiers into words.
                    log.warning(
                        "index_text_analysis_outdated",
                        index=self._name,
                        fix="python -m atlas.reindex --wipe",
                    )
        self._ready = True

    async def is_empty(self) -> bool:
        async with self._client() as c:
            r = await c.get(f"/{self._name}/_count")
            if r.status_code == 404:
                return True
            _raise_for_status(r)
        return int(r.json()["count"]) == 0

    async def drop(self) -> None:
        """Delete the whole index. It is derived data, rebuilt by `python -m atlas.reindex`."""
        async with self._client() as c:
            r = await c.delete(f"/{self._name}")
            if r.status_code not in (200, 404):
                _raise_for_status(r)
        self._ready = False

    async def upsert(self, chunks: list[IndexedChunk]) -> None:
        if not chunks:
            return
        lines: list[str] = []
        for ch in chunks:
            lines.append(json.dumps({"index": {"_index": self._name, "_id": str(ch.chunk_id)}}))
            lines.append(
                json.dumps(
                    {
                        "tenant_id": str(ch.tenant_id),
                        "document_id": str(ch.document_id),
                        "version_id": str(ch.version_id),
                        "ordinal": ch.ordinal,
                        "text": ch.text,
                        "section": ch.section,
                        "principals": ch.principals,
                        "embedding": ch.embedding,
                    }
                )
            )
        async with self._client() as c:
            r = await c.post(
                f"/_bulk?refresh={self._refresh}",
                content="\n".join(lines) + "\n",
                headers={"Content-Type": "application/x-ndjson"},
            )
            _raise_for_status(r)
            if r.json().get("errors"):
                raise RuntimeError("bulk indexing reported item errors")

    async def _by_query(self, path: str, body: dict[str, Any]) -> None:
        """Apply a change to every matching chunk, or raise so the caller retries.

        A by-query request only sees refreshed documents, so refresh first: chunks written a
        moment ago must not be skipped. Version conflicts and shard failures are errors too, never
        silently ignored, because the outbox row is marked done when this returns.
        """
        async with self._client() as c:
            for attempt in range(1, BY_QUERY_ATTEMPTS + 1):
                _raise_for_status(await c.post(f"/{self._name}/_refresh"))
                r = await c.post(f"/{self._name}/{path}?refresh={self._refresh}", json=body)
                if r.status_code != 503:
                    break
                # Indexes made before derived source was turned off can still hit this.
                await self._log_shard_state(c)
                if attempt < BY_QUERY_ATTEMPTS:
                    await asyncio.sleep(0.5 * attempt)
            _raise_for_status(r)
            out = r.json()
            if out.get("failures") or out.get("version_conflicts"):
                raise RuntimeError(f"{path} on {self._name} did not apply to every chunk")

    async def _log_shard_state(self, c: httpx.AsyncClient) -> None:
        """A 503 with no shard named means no shard was there to search. Record what the cluster
        thought of the index at that moment, so the cause can be read from the log."""
        try:
            health = await c.get(f"/_cluster/health/{self._name}", params={"level": "shards"})
            shards = await c.get(f"/_cat/shards/{self._name}", params={"format": "json"})
            log.warning(
                "opensearch_shard_state", health=health.text[:1500], shards=shards.text[:1500]
            )
        except httpx.HTTPError:
            log.warning("opensearch_shard_state_unavailable", exc_info=True)

    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version: uuid.UUID
    ) -> None:
        await self._by_query(
            "_delete_by_query",
            {
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenant_id": str(tenant_id)}},
                            {"term": {"document_id": str(document_id)}},
                        ],
                        "must_not": [{"term": {"version_id": str(keep_version)}}],
                    }
                }
            },
        )

    async def delete_unlisted(
        self, tenant_id: uuid.UUID, version_id: uuid.UUID, keep: list[uuid.UUID]
    ) -> None:
        await self._by_query(
            "_delete_by_query",
            {
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenant_id": str(tenant_id)}},
                            {"term": {"version_id": str(version_id)}},
                        ],
                        "must_not": [{"ids": {"values": [str(k) for k in keep]}}],
                    }
                }
            },
        )

    async def count_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> int:
        query = {
            "bool": {
                "filter": [
                    {"term": {"tenant_id": str(tenant_id)}},
                    {"term": {"document_id": str(document_id)}},
                ]
            }
        }
        async with self._client() as c:
            _raise_for_status(await c.post(f"/{self._name}/_refresh"))
            r = await c.post(f"/{self._name}/_count", json={"query": query})
            _raise_for_status(r)
            return int(r.json()["count"])

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._by_query(
            "_delete_by_query",
            {
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenant_id": str(tenant_id)}},
                            {"term": {"document_id": str(document_id)}},
                        ]
                    }
                }
            },
        )

    async def set_principals(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, principals: list[str]
    ) -> None:
        await self._by_query(
            "_update_by_query",
            {
                "script": {
                    "source": "ctx._source.principals = params.p",
                    "params": {"p": principals},
                },
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenant_id": str(tenant_id)}},
                            {"term": {"document_id": str(document_id)}},
                        ]
                    }
                },
            },
        )

    async def _scan(
        self, matching: dict[str, Any], vector: list[float], k: int
    ) -> list[tuple[uuid.UUID, float]]:
        """The nearest passages among all that match, compared one by one."""
        script = {
            "lang": "knn",
            "source": "knn_score",
            "params": {"field": "embedding", "query_value": vector, "space_type": "cosinesimil"},
        }
        return await self._ids(
            {"size": k, "query": {"script_score": {"query": matching, "script": script}}}
        )

    async def _ids(self, body: dict[str, Any]) -> list[tuple[uuid.UUID, float]]:
        async with self._client() as c:
            r = await c.post(f"/{self._name}/_search", json={**body, "_source": False})
            if r.status_code == 404 and "index_not_found" in r.text:
                return []  # nothing has been ingested yet
            _raise_for_status(r)
        return [(uuid.UUID(h["_id"]), float(h["_score"])) for h in r.json()["hits"]["hits"]]

    async def bm25(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        query: str,
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        if documents is not None and not documents:
            return []
        return await self._ids(
            {
                "size": k,
                "query": {
                    "bool": {
                        "must": [
                            {
                                "multi_match": {
                                    "query": query,
                                    "fields": ["text", "section^1.5"],
                                }
                            }
                        ],
                        "filter": _filter(tenant_id, principals, documents, without)["bool"][
                            "filter"
                        ],
                    }
                },
            }
        )

    def tune_search(self, *, ef_search: int | None = None) -> None:
        """Change the search effort between benchmark runs. None goes back to the default."""
        self._ef_search = ef_search or EF_SEARCH

    async def knn(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        vector: list[float],
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        """Scores are cosine similarity mapped to 0..1 (OpenSearch's cosinesimil convention)."""
        if not any(vector) or (documents is not None and not documents):
            return []  # a zero vector has no direction, and OpenSearch refuses it with a 400
        if documents is not None and self._scan_scoped:
            matching = _filter(tenant_id, principals, documents, without)
            return await self._scan(matching, vector, k)
        # Lucene searches as many candidates as `k` asks for, so more search effort is a larger
        # `k` with `size` cutting the reply back to what the caller wanted.
        candidates = max(k, self._ef_search)
        return await self._ids(
            {
                "size": k,
                "query": {
                    "knn": {
                        "embedding": {
                            "vector": vector,
                            "k": candidates,
                            # Inside the k-NN clause, so the filter narrows the candidate set
                            # instead of trimming a fixed top-k afterwards.
                            "filter": _filter(tenant_id, principals, documents, without),
                        }
                    }
                },
            }
        )


class MemoryIndex:
    """Brute-force stand-in with the same filtering semantics, for tests."""

    def __init__(self) -> None:
        self.docs: dict[uuid.UUID, IndexedChunk] = {}

    async def ensure(self) -> None:
        return None

    async def is_empty(self) -> bool:
        return not self.docs

    async def drop(self) -> None:
        self.docs.clear()

    async def upsert(self, chunks: list[IndexedChunk]) -> None:
        for ch in chunks:
            self.docs[ch.chunk_id] = ch

    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version: uuid.UUID
    ) -> None:
        self.docs = {
            k: v
            for k, v in self.docs.items()
            if not (
                v.tenant_id == tenant_id
                and v.document_id == document_id
                and v.version_id != keep_version
            )
        }

    async def delete_unlisted(
        self, tenant_id: uuid.UUID, version_id: uuid.UUID, keep: list[uuid.UUID]
    ) -> None:
        wanted = set(keep)
        self.docs = {
            k: v
            for k, v in self.docs.items()
            if not (v.tenant_id == tenant_id and v.version_id == version_id and k not in wanted)
        }

    async def count_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> int:
        return sum(
            v.tenant_id == tenant_id and v.document_id == document_id for v in self.docs.values()
        )

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        self.docs = {
            k: v
            for k, v in self.docs.items()
            if not (v.tenant_id == tenant_id and v.document_id == document_id)
        }

    async def set_principals(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, principals: list[str]
    ) -> None:
        for k, v in list(self.docs.items()):
            if v.tenant_id == tenant_id and v.document_id == document_id:
                self.docs[k] = IndexedChunk(**{**v.__dict__, "principals": principals})

    def _visible(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        documents: list[uuid.UUID] | None,
        without: list[uuid.UUID] | None,
    ) -> list[IndexedChunk]:
        left_out = set(without or ())
        want = set(principals)
        only = None if documents is None else set(documents)
        return [
            v
            for v in self.docs.values()
            if v.tenant_id == tenant_id
            and want & set(v.principals)
            and (only is None or v.document_id in only)
            and v.document_id not in left_out
        ]

    async def bm25(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        query: str,
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        q = set(_words(query))
        # The heading counts for more than the body, as in the OpenSearch query.
        scored = [
            (
                len(q & set(_words(v.text))) + 1.5 * len(q & set(_words(v.section or ""))),
                v.chunk_id,
            )
            for v in self._visible(tenant_id, principals, documents, without)
        ]
        return [(i, float(s)) for s, i in sorted(scored, key=lambda x: -x[0])[:k] if s > 0]

    async def knn(
        self,
        tenant_id: uuid.UUID,
        principals: list[str],
        vector: list[float],
        k: int,
        documents: list[uuid.UUID] | None = None,
        without: list[uuid.UUID] | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        if not any(vector):
            return []

        def cos(a: list[float], b: list[float]) -> float:
            return sum(x * y for x, y in zip(a, b, strict=True)) / (
                math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1.0
            )

        scored = [
            (cos(vector, v.embedding), v.chunk_id)
            for v in self._visible(tenant_id, principals, documents, without)
        ]
        return [(i, (1.0 + s) / 2.0) for s, i in sorted(scored, key=lambda x: -x[0])[:k]]
