"""Test harness with a real PostgreSQL, so row-level security is exercised, not mocked.

Needs a reachable server and a superuser DSN in ATLAS_TEST_ADMIN_URL (falls back to the local
Compose stack using POSTGRES_ADMIN_PASSWORD from the repo .env). The roles atlas_owner and
atlas_app must exist (the Compose init script or CI setup creates them). Tests do not use their
passwords: they connect as the superuser and SET ROLE, which keeps RLS semantics identical.
"""

import os
import re
import secrets
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from atlas.auth.tokens import TokenVerifier
from atlas.ingestion.embeddings import HashEmbedder
from atlas.ingestion.index import MemoryIndex
from atlas.ingestion.runtime import Runtime
from atlas.ingestion.storage import MemoryStore
from atlas.main import create_app

ISSUER = "http://idp.test/realms/atlas"
AUDIENCE = "atlas-api"
REPO_ROOT = Path(__file__).resolve().parents[3]


def _admin_url() -> str | None:
    url = os.environ.get("ATLAS_TEST_ADMIN_URL")
    if url:
        return url
    env = REPO_ROOT / ".env"
    if env.exists():
        m = re.search(r"^POSTGRES_ADMIN_PASSWORD=(.+)$", env.read_text(), re.M)
        if m:
            return f"postgresql://atlas_admin:{m.group(1).strip()}@127.0.0.1:5432/postgres"
    return None


@pytest.fixture(scope="session")
def test_db_name() -> Iterator[str]:
    admin = _admin_url()
    if not admin:
        pytest.skip("ATLAS_TEST_ADMIN_URL is not set and no local .env was found")
    name = f"atlas_test_{secrets.token_hex(4)}"
    try:
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as conn:
            conn.execute(f'CREATE DATABASE "{name}" OWNER atlas_owner')
    except psycopg.OperationalError as exc:
        if os.environ.get("ATLAS_TEST_ADMIN_URL"):
            # CI sets this on purpose. Skipping would let a green run prove nothing about
            # row-level security, so a missing database is a failure there.
            pytest.fail(f"PostgreSQL not reachable at ATLAS_TEST_ADMIN_URL: {exc}")
        pytest.skip(f"PostgreSQL not reachable: {exc}")
    db_admin = make_url(admin).set(database=name).render_as_string(hide_password=False)
    with psycopg.connect(db_admin, autocommit=True) as conn:
        conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        conn.execute("GRANT ALL ON SCHEMA public TO atlas_owner")
        conn.execute("GRANT USAGE ON SCHEMA public TO atlas_app")
    os.environ["ATLAS_MIGRATION_DATABASE_URL"] = (
        make_url(admin)
        .set(drivername="postgresql+psycopg", database=name)
        .render_as_string(hide_password=False)
    )
    os.environ["ATLAS_MIGRATION_SET_ROLE"] = "atlas_owner"
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "apps" / "api" / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "apps" / "api" / "migrations"))
    command.upgrade(cfg, "head")
    try:
        yield name
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def db_admin_dsn(test_db_name: str) -> str:
    admin = _admin_url()
    assert admin
    return make_url(admin).set(database=test_db_name).render_as_string(hide_password=False)


@pytest.fixture(autouse=True)
def clean_tables(request: pytest.FixtureRequest) -> Iterator[None]:
    """Empty every table between tests, as the superuser (which bypasses RLS)."""
    yield
    if "db_admin_dsn" in request.fixturenames:
        dsn = request.getfixturevalue("db_admin_dsn")
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("TRUNCATE users, tenants CASCADE")


@pytest.fixture
async def engine(db_admin_dsn: str) -> AsyncIterator[AsyncEngine]:
    """An engine whose every connection runs as atlas_app, the runtime role."""
    url = make_url(db_admin_dsn).set(drivername="postgresql+asyncpg")
    # A startup parameter, not a SET ROLE statement: SET ROLE is transactional, so the pool's
    # rollback-on-return would silently revert the connection to the superuser.
    eng = create_async_engine(
        url, pool_size=5, connect_args={"server_settings": {"role": "atlas_app"}}
    )

    yield eng
    await eng.dispose()


@pytest.fixture(scope="session")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def verifier(rsa_key: rsa.RSAPrivateKey) -> TokenVerifier:
    public = rsa_key.public_key()
    return TokenVerifier(issuer=ISSUER, audience=AUDIENCE, key_resolver=lambda _t: public)


@pytest.fixture
def make_token(rsa_key: rsa.RSAPrivateKey) -> Callable[..., str]:
    def _make(
        name: str,
        *,
        verified: bool = True,
        audience: str = AUDIENCE,
        issuer: str = ISSUER,
        expires_in: int = 300,
        email: str | None = None,
        groups: list[str] | None = None,
        listed: bool = False,
        issued_ago: int = 0,
        subject: str | None = None,
    ) -> str:
        now = datetime.now(UTC) - timedelta(seconds=issued_ago)
        extra: dict[str, object] = {} if groups is None else {"groups": groups}
        if listed:
            extra["groups_listed"] = True
        return jwt.encode(
            {
                **extra,
                "sub": subject or f"sub-{name}",
                "email": email or f"{name}@example.test",
                "email_verified": verified,
                "name": name.title(),
                "iss": issuer,
                "aud": audience,
                "iat": now,
                "exp": now + timedelta(seconds=expires_in),
            },
            rsa_key,
            algorithm="RS256",
        )

    return _make


@pytest.fixture
def runtime() -> Runtime:
    """In-memory storage and index, a deterministic embedder, and a recording dispatcher."""
    rt = Runtime(
        store=MemoryStore(),
        index=MemoryIndex(),
        embedder=HashEmbedder(64),
        dispatch=lambda tenant, job: rt.dispatched.append((tenant, job)),  # type: ignore[attr-defined]
    )
    rt.dispatched = []  # type: ignore[attr-defined]
    return rt


@pytest.fixture
async def client(
    engine: AsyncEngine, verifier: TokenVerifier, runtime: Runtime
) -> AsyncIterator[AsyncClient]:
    app = create_app()
    app.state.engine = engine
    app.state.verifier = verifier
    app.state.runtime = runtime
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class Actor:
    """A logged-in test user who can call the API in a chosen workspace."""

    def __init__(self, client: AsyncClient, token: str) -> None:
        self._client = client
        self.token = token

    def headers(self, tenant: uuid.UUID | str | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}"}
        if tenant:
            h["X-Tenant-ID"] = str(tenant)
        return h

    async def call(
        self, method: str, path: str, tenant: uuid.UUID | str | None = None, **kw: object
    ):  # type: ignore[no-untyped-def]
        return await self._client.request(
            method,
            f"/api/v1{path}",
            headers=self.headers(tenant),
            **kw,  # type: ignore[arg-type]
        )

    async def user_id(self) -> str:
        return (await self.call("GET", "/me")).json()["user_id"]


@pytest.fixture
def actor(client: AsyncClient, make_token: Callable[..., str]) -> Callable[..., Actor]:
    def _actor(name: str, **kw: object) -> Actor:
        return Actor(client, make_token(name, **kw))

    return _actor
