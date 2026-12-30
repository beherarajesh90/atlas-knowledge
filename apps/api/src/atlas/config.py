"""Runtime configuration. Every value comes from the environment; nothing secret is defaulted."""

import uuid
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConnectorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["folder", "slack_export", "slack"] = "folder"
    path: str = ""  # a directory on the server; Slack read live has none
    workspace: uuid.UUID

    @model_validator(mode="after")
    def _path_where_it_reads_files(self) -> "ConnectorConfig":
        if bool(self.path) == (self.kind == "slack"):
            raise ValueError(
                f'a "{self.kind}" connector {"takes no" if self.path else "needs a"} path'
            )
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATLAS_", env_file=".env", extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"

    # Dependencies. DSNs carry credentials, so they have no defaults and are never logged.
    database_url: str = Field(default="", repr=False)
    redis_url: str = Field(default="", repr=False)
    # Which engine holds the search index. Changing it means rebuilding the index from Postgres:
    # python -m atlas.reindex --wipe
    search_backend: Literal["opensearch", "qdrant"] = "qdrant"
    opensearch_url: str = "http://localhost:9200"
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = Field(default="", repr=False)  # empty: Qdrant asks for none
    storage_health_url: str = ""

    # Object storage (S3 API). Credentials have no defaults.
    storage_endpoint: str = "http://localhost:8333"
    storage_bucket: str = "atlas"
    storage_access_key: str = Field(default="", repr=False)
    storage_secret_key: str = Field(default="", repr=False)

    # Encrypts every new stored file with AES-256-GCM. 32 random bytes in base64; losing it loses
    # the files. Older keys, comma-separated, are only used to read what they encrypted.
    storage_encryption_key: str = Field(default="", repr=False)
    storage_encryption_old_keys: str = Field(default="", repr=False)
    # "host:port" of a ClamAV daemon that every file must pass before it is read. Empty: no scan.
    clamav_address: str = ""

    # Embeddings and the search index. The vector size must match the model.
    embedding_provider: str = "fastembed"  # "fastembed" runs locally; "hash" is for tests
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # Text some models expect in front of a question or a passage. Both are part of the index's
    # model id, so changing one means `python -m atlas.reindex --wipe`.
    # Where the maintenance service notes each purge, on a volume that backups leave out, so a
    # restored backup can be purged again (`python -m atlas.purge_replay`). Empty: not kept.
    purge_ledger: str = ""
    embedding_query_prefix: str = ""
    embedding_passage_prefix: str = ""
    usage_retention_days: int = 400  # usage rows older than this are deleted; 0 keeps them
    embedding_threads: int = 2  # math threads one embedding call may use
    embedding_concurrency: int = 4  # embedding calls allowed to run at the same moment
    embedding_dimension: int = 384
    # "local" reorders search results with a cross-encoder before passages are chosen.
    reranker: Literal["none", "local"] = "none"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    # Results taken from search before passages are chosen; more when a reranker sorts them.
    search_hits: int = Field(12, ge=1, le=50)
    rerank_hits: int = Field(24, ge=1, le=50)
    rerank_timeout_seconds: float = 15.0  # then the answer uses search's order
    # Ask the answering model to turn a follow-up into a question that can be searched on its own.
    rewrite_follow_ups: bool = False
    rewrite_timeout_seconds: float = 10.0
    index_name: str = "atlas-chunks-v1"
    max_upload_bytes: int = 20 * 1024 * 1024

    # Where file bytes are turned into text. "service" sends them to the parser container, which
    # reads each file in its own limited process. "inprocess" parses inside the worker and is for
    # tests and development only.
    parser_mode: Literal["inprocess", "service"] = "inprocess"
    parser_url: str = "http://parser:8090"
    parser_request_seconds: float = 60.0
    parser_ocr_request_seconds: float = 120.0
    # Total time a file may spend in text recognition. Batches after this are named as unread.
    parser_ocr_file_budget_seconds: float = 480.0
    # How long a job waits for a free reader before giving up and being retried later, and how
    # often it asks. The wait does not count against the file budget.
    parser_busy_wait_seconds: float = 600.0
    parser_busy_poll_seconds: float = 3.0
    # Everything one ingestion job may spend, reading and describing together. It is below the
    # worker's own time limit (15 minutes), so running out is a note on the file, never a kill.
    ingest_job_budget_seconds: float = 660.0

    # Adding documents from a web address. The server fetches the page, so it must never be
    # allowed to reach internal addresses. The last switch exists only so local tests can fetch
    # from a server on this machine; it is off by default and must stay off anywhere real.
    url_ingest_enabled: bool = True
    url_allowed_hosts: str = ""  # comma-separated; empty allows any public site
    url_fetch_deadline_seconds: float = 10.0
    url_max_redirects: int = 3
    url_max_fetches_per_user: int = 3
    url_allow_private_addresses_for_dev_only: bool = False

    # Answer generation. "ollama" talks to a local Ollama; "openai" is any OpenAI-style endpoint
    # such as OpenRouter; "fake" is for tests. The remote key is write-only, is sent only to
    # llm_base_url, and has its own name so no unrelated variable can be picked up by mistake.
    llm_provider: str = "ollama"
    llm_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen3.5:4b"
    llm_remote_api_key: str = Field(default="", repr=False)
    llm_num_ctx: int = 8192
    llm_max_tokens: int = 700
    llm_keep_alive: str = "30m"
    llm_connect_timeout: float = 5.0
    llm_first_token_timeout: float = 180.0  # a cold local model can take a minute to load
    llm_idle_timeout: float = 60.0
    llm_total_timeout: float = 300.0
    # The model that describes charts and diagrams (version 0.2.2). Empty provider means none is
    # configured and the workspace switch cannot be turned on. It has its own address and key, so
    # a vision model can live elsewhere than the answer model. Descriptions are off per workspace
    # until an admin turns them on.
    vision_provider: str = ""  # "", "ollama", "openai" or "fake"
    vision_base_url: str = "http://localhost:11434"
    vision_model: str = ""
    vision_remote_api_key: str = Field(default="", repr=False)
    vision_timeout_seconds: float = 120.0
    vision_max_tokens: int = 300
    vision_file_budget_seconds: float = 600.0  # all the pictures of one file together
    # Evidence handed to the model, in rough tokens, and the similarity below which nothing is
    # considered relevant. The threshold is calibrated on evals/datasets, not guessed.
    answer_context_tokens: int = 2800
    # Research mode (ADR 0024). `research_enabled` decides whether the mode exists on this server;
    # a workspace admin still has to turn it on. The ceilings bound what an admin may allow for
    # one question.
    research_enabled: bool = True
    research_ceiling_calls: int = Field(12, ge=1, le=100)
    research_ceiling_seconds: int = Field(180, ge=5, le=3600)
    research_ceiling_tokens: int = Field(150_000, ge=25_000, le=2_000_000)
    # How many passages the model is shown, how many of them one document may supply, and whether
    # a document's passages are put next to each other.
    answer_max_passages: int = Field(8, ge=1, le=30)
    answer_max_per_document: int = Field(5, ge=1, le=30)
    answer_group_by_document: bool = False
    # Show the model the rewritten follow-up under the question the person typed.
    answer_with_rewritten_question: bool = False
    # Show the passage before and after each chosen one, and how its document begins.
    answer_with_neighbours: bool = True
    answer_opening_chars: int = Field(200, ge=0, le=600)
    # The same start of the document, added to what search indexes. Changing it needs
    # `python -m atlas.reindex`.
    index_opening_chars: int = Field(200, ge=0, le=600)
    # Models a workspace admin may choose in Settings, besides llm_model (comma separated), and
    # prices in dollars per million tokens as JSON {"model": [input, output]} for cost estimates
    # when the provider does not report a cost.
    llm_allowed_models: str = ""
    # A larger model asked once when llm_model says it can't answer, in workspaces that turn that
    # on. It must be one of the allowed models. Empty: no second model.
    llm_strong_model: str = ""
    llm_prices: str = "{}"
    answer_min_similarity: float = 0.75

    # Readiness probes must answer quickly or be reported as failed.
    readiness_timeout_seconds: float = 2.0

    # OIDC. The API only validates tokens; login happens in the browser against the IdP.
    max_workspaces_per_person: int = 10  # how many one person may create
    # Workspaces that may take group members from the sign-in provider. Empty means any.
    group_link_workspaces: list[uuid.UUID] = []
    # Sources kept in step with a workspace, as JSON (ADR 0034). Paths come only from here.
    connectors: list[ConnectorConfig] = []
    connector_interval_seconds: int = Field(300, ge=10)
    # Whoever sends this as a bearer token may read /metrics. Unset, there is no /metrics.
    metrics_token: SecretStr | None = None
    # The token of the Slack app a "slack" connector reads with.
    slack_token: SecretStr | None = None

    @field_validator("connectors")
    @classmethod
    def _one_source_per_name(cls, sources: list[ConnectorConfig]) -> list[ConnectorConfig]:
        if len({(s.workspace, s.name) for s in sources}) != len(sources):
            raise ValueError("two connectors have the same name in one workspace")
        folders = [PurePosixPath(s.path.replace("\\", "/")) for s in sources if s.path]
        if any(a != b and a.is_relative_to(b) for a in folders for b in folders):
            # The outer one would read the inner one's files under its own permissions.
            raise ValueError("one connector's folder is inside another's")
        return sources

    oidc_issuer: str = ""
    oidc_jwks_url: str = ""
    oidc_audience: str = "atlas-api"

    # Tracing is off unless an OTLP endpoint is configured.
    otel_endpoint: str = ""
    otel_service_name: str = "atlas-api"

    @property
    def hits_wanted(self) -> int:
        return self.search_hits if self.reranker == "none" else self.rerank_hits


@lru_cache
def get_settings() -> Settings:
    return Settings()
