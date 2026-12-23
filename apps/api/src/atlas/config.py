"""Runtime configuration. Every value comes from the environment; nothing secret is defaulted."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATLAS_", env_file=".env", extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"

    # Dependencies. DSNs carry credentials, so they have no defaults and are never logged.
    database_url: str = Field(default="", repr=False)
    redis_url: str = Field(default="", repr=False)
    opensearch_url: str = "http://localhost:9200"
    storage_health_url: str = ""

    # Object storage (S3 API). Credentials have no defaults.
    storage_endpoint: str = "http://localhost:8333"
    storage_bucket: str = "atlas"
    storage_access_key: str = Field(default="", repr=False)
    storage_secret_key: str = Field(default="", repr=False)

    # Embeddings and the search index. The vector size must match the model.
    embedding_provider: str = "fastembed"  # "fastembed" runs locally; "hash" is for tests
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dimension: int = 384
    index_name: str = "atlas-chunks-v1"
    max_upload_bytes: int = 20 * 1024 * 1024

    # Readiness probes must answer quickly or be reported as failed.
    readiness_timeout_seconds: float = 2.0

    # OIDC. The API only validates tokens; login happens in the browser against the IdP.
    oidc_issuer: str = ""
    oidc_jwks_url: str = ""
    oidc_audience: str = "atlas-api"

    # Tracing is off unless an OTLP endpoint is configured.
    otel_endpoint: str = ""
    otel_service_name: str = "atlas-api"


@lru_cache
def get_settings() -> Settings:
    return Settings()
