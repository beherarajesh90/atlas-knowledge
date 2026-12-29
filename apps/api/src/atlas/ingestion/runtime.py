"""The collaborators ingestion and search need, built once per process."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import structlog

from atlas.config import Settings
from atlas.ingestion.embeddings import Embedder, make_embedder
from atlas.ingestion.fetcher import Fetcher
from atlas.ingestion.index import OpenSearchIndex, SearchIndex
from atlas.ingestion.qdrant_index import QdrantIndex
from atlas.ingestion.sealed import SealedStore
from atlas.ingestion.storage import ObjectStore, S3Store
from atlas.rag.llm import LLM, FakeLLM, make_llm
from atlas.rag.rerank import NoopReranker, Reranker, make_reranker
from atlas.rag.vision import Describer, make_describer

log = structlog.get_logger()

Dispatch = Callable[[uuid.UUID, uuid.UUID], None]


@dataclass
class Runtime:
    store: ObjectStore
    index: SearchIndex
    embedder: Embedder
    dispatch: Dispatch
    llm: LLM = field(default_factory=FakeLLM)
    reranker: Reranker = field(default_factory=NoopReranker)
    settings: Settings | None = None
    fetcher: Fetcher | None = None  # set by tests; otherwise built from the settings
    describer: Describer | None = None  # None: no vision model, descriptions cannot be on
    _by_model: dict[str, LLM] = field(default_factory=dict)

    def llm_for(self, model: str | None) -> LLM:
        """The model a workspace chose, if it is on the server's allow-list; otherwise the default.

        Provider, address and key always come from the server's settings, so a workspace can pick
        a model name but never send requests, or the key, anywhere else.
        """
        from atlas.usage import allowed_models

        if not model or self.settings is None or model == self.llm.model:
            return self.llm
        if model not in allowed_models(self.settings):
            return self.llm
        if model not in self._by_model:
            self._by_model[model] = make_llm(self.settings, model)
        return self._by_model[model]


def default_dispatch(tenant_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Send the job to the queue. Failure is logged, not raised: the sweeper re-sends it."""
    try:
        from atlas.worker import ingest_document

        ingest_document.send(str(tenant_id), str(job_id))
    except Exception:  # noqa: BLE001
        log.warning("dispatch_failed", job_id=str(job_id), exc_info=True)


def make_index(settings: Settings, model_id: str) -> SearchIndex:
    if settings.search_backend == "qdrant":
        return QdrantIndex(
            settings.qdrant_url,
            settings.index_name,
            settings.embedding_dimension,
            model_id=model_id,
            api_key=settings.qdrant_api_key,
        )
    return OpenSearchIndex(
        settings.opensearch_url,
        settings.index_name,
        settings.embedding_dimension,
        model_id=model_id,
    )


def build_runtime(settings: Settings) -> Runtime:
    embedder = make_embedder(settings)
    log.info("search_backend", backend=settings.search_backend, index=settings.index_name)
    return Runtime(
        store=SealedStore(
            S3Store(settings),
            settings.storage_encryption_key,
            settings.storage_encryption_old_keys,
        ),
        index=make_index(settings, embedder.model_id),
        embedder=embedder,
        dispatch=default_dispatch,
        llm=make_llm(settings),
        reranker=make_reranker(settings),
        describer=make_describer(settings),
        settings=settings,
    )
