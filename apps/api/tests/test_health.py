import pytest
from httpx import ASGITransport, AsyncClient

from atlas import health
from atlas.main import create_app


@pytest.fixture
async def client():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_live_ok(client: AsyncClient) -> None:
    resp = await client.get("/health/live")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_request_id_is_minted_and_echoed(client: AsyncClient) -> None:
    resp = await client.get("/health/live")
    assert len(resp.headers["x-request-id"]) >= 8


async def test_request_id_accepts_valid_inbound(client: AsyncClient) -> None:
    resp = await client.get("/health/live", headers={"X-Request-ID": "abc-12345678"})
    assert resp.headers["x-request-id"] == "abc-12345678"


async def test_request_id_rejects_malformed_inbound(client: AsyncClient) -> None:
    resp = await client.get("/health/live", headers={"X-Request-ID": "bad id\r\nX: y"})
    assert resp.headers["x-request-id"] != "bad id"


async def test_ready_ok_when_all_dependencies_ok(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ok(_: object) -> None:
        return None

    monkeypatch.setattr(health, "CHECKS", {n: ok for n in health.CHECKS})
    resp = await client.get("/health/ready")
    assert resp.status_code == 200
    assert set(resp.json()["dependencies"].values()) == {"ok"}


async def test_ready_reports_which_dependency_is_down_without_leaking_detail(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ok(_: object) -> None:
        return None

    async def boom(_: object) -> None:
        raise ConnectionError("postgres://user:secret@db:5432 refused")

    monkeypatch.setattr(health, "CHECKS", {"postgres": boom, "redis": ok})
    resp = await client.get("/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["dependencies"] == {"postgres": "unavailable", "redis": "ok"}
    assert "secret" not in resp.text


async def test_ready_times_out_slow_dependency(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from atlas.config import get_settings

    async def slow(_: object) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(health, "CHECKS", {"opensearch": slow})
    monkeypatch.setenv("ATLAS_READINESS_TIMEOUT_SECONDS", "0.05")
    get_settings.cache_clear()
    try:
        resp = await client.get("/health/ready")
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 503
    assert resp.json()["dependencies"] == {"opensearch": "unavailable"}
