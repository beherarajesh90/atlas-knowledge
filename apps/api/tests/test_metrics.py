"""/metrics: behind a token, counted across workspaces, and naming nothing."""

# ruff: noqa: F811

import re
from pathlib import Path

from pydantic import SecretStr

from atlas.config import get_settings
from atlas.observability import metrics
from test_ingestion_api import org, upload  # noqa: F401  (org is a fixture)

ALERTS = Path(__file__).resolve().parents[3] / "infra" / "ops" / "alerts.yml"
TOKEN = "a-metrics-token-for-the-test"


def with_token(client) -> None:  # type: ignore[no-untyped-def]
    app = client._transport.app
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"metrics_token": SecretStr(TOKEN)}
    )


async def scrape(client, token: str = TOKEN):  # type: ignore[no-untyped-def]
    return await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})


def value(body: str, series: str) -> float:
    (found,) = re.findall(rf"^{re.escape(series)} (\S+)$", body, re.MULTILINE)
    return float(found)


async def test_it_isnt_there_without_a_token_and_needs_the_right_one(client) -> None:  # type: ignore[no-untyped-def]
    assert (await client.get("/metrics")).status_code == 404
    assert (await scrape(client)).status_code == 404
    with_token(client)
    assert (await client.get("/metrics")).status_code == 401
    assert (await scrape(client, TOKEN[:-1])).status_code == 401
    assert (await scrape(client, TOKEN + "x")).status_code == 401
    assert (await scrape(client)).status_code == 200


async def test_it_counts_every_workspace_and_names_nothing(client, org) -> None:  # type: ignore[no-untyped-def]
    with_token(client)
    before = (await scrape(client)).text
    await upload(org["alice"], org["tenant"], "secret-merger-plan.md", b"# Merger\n\nWith Initech.")
    body = (await scrape(client)).text
    active = 'atlas_documents{status="active"}'
    assert value(body, active) == value(before, active) + 1
    assert value(body, "atlas_workspaces") >= 1
    assert value(body, 'atlas_connector_sources{status="paused"}') == 0  # printed at zero
    assert value(body, 'atlas_http_requests_total{code="2xx"}') > 0
    for private in ("merger", "Initech", "alice", "@", str(org["tenant"]), TOKEN):
        assert private not in body
    labels = set(re.findall(r"\{(\w+)=", body))
    assert labels == {"version", "dependency", "status", "code"}


async def test_every_metric_an_alert_reads_exists(client) -> None:  # type: ignore[no-untyped-def]
    with_token(client)
    body = (await scrape(client)).text
    named = set(re.findall(r"\batlas_[a-z_]+", ALERTS.read_text(encoding="utf-8")))
    printed = set(re.findall(r"^(atlas_[a-z_]+)", body, re.MULTILINE))
    assert named and named <= printed


async def test_a_database_that_is_down_leaves_the_totals_out(client) -> None:  # type: ignore[no-untyped-def]
    class Down:
        def connect(self):  # type: ignore[no-untyped-def]
            raise OSError("no database")

    body = await metrics.render(get_settings(), Down(), metrics.HttpStats())  # type: ignore[arg-type]
    assert "atlas_documents" not in body and "atlas_dependency_up" in body
