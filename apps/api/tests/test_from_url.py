"""Documents made from a web address, through the real endpoints and the ingestion pipeline."""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from atlas.api.v1 import ingest as ingest_module
from atlas.config import get_settings
from atlas.ingestion.fetcher import Fetcher
from atlas.ingestion.pipeline import process_job
from atlas.ingestion.runtime import Runtime
from helpers import add_member, make_workspace
from test_fetcher import PUBLIC, PUBLIC2, Scripted, page, redirect, resolver, settings

HTML_A = (
    b"<html><head><title>Leave policy</title></head><body><h1>Leave</h1>"
    b"<p>Full-time staff receive 25 days of annual leave.</p></body></html>"
)
HTML_B = HTML_A.replace(b"25 days", b"28 days")


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma = actor("alice"), actor("kim"), actor("emma")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma}


def serve(runtime: Runtime, body: bytes, **kw: object) -> Scripted:
    """Make the next fetches return `body` from a public address."""
    backend = Scripted({PUBLIC: page(body)})
    runtime.fetcher = Fetcher(settings(**kw), resolver=resolver, inner=backend)
    return backend


async def add(who, tenant, url="http://good.test/handbook/leave", **extra):  # type: ignore[no-untyped-def]
    return await who.call("POST", "/documents/from-url", tenant, json={"url": url, **extra})


async def test_a_web_page_becomes_a_searchable_document(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    serve(runtime, HTML_A)
    resp = await add(org["kim"], t, "http://good.test/handbook/leave?session=abc123")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert await process_job(engine, runtime, t, uuid.UUID(body["job_id"])) == "succeeded"

    doc = (await org["kim"].call("GET", f"/documents/{body['document_id']}", t)).json()
    assert doc["title"] == "Leave policy" and doc["filename"] == "leave.html"
    versions = (
        await org["kim"].call("GET", f"/documents/{body['document_id']}/versions", t)
    ).json()
    assert versions[0]["source_url"] == "http://good.test/handbook/leave?session=abc123"
    assert versions[0]["fetched_at"] is not None

    hits = (await org["kim"].call("POST", "/search", t, json={"query": "annual leave days"})).json()
    assert "25 days" in hits["hits"][0]["text"]
    # Private until shared, like any upload.
    other = (await org["emma"].call("POST", "/search", t, json={"query": "annual leave"})).json()
    assert other["hits"] == []

    # The audit log names the host and path and leaves out the query string, which can hold a token.
    events = (await org["alice"].call("GET", "/admin/audit-events", t)).json()
    text = str(events)
    assert "good.test" in text and "handbook" not in text and "abc123" not in text


async def test_a_title_can_be_given(runtime, org) -> None:  # type: ignore[no-untyped-def]
    serve(runtime, HTML_A)
    resp = await add(org["kim"], org["tenant"], title="Our leave rules")
    doc = (
        await org["kim"].call("GET", f"/documents/{resp.json()['document_id']}", org["tenant"])
    ).json()
    assert doc["title"] == "Our leave rules"


async def test_only_people_who_may_add_documents_can_add_addresses(runtime, org) -> None:  # type: ignore[no-untyped-def]
    backend = serve(runtime, HTML_A)
    resp = await add(org["emma"], org["tenant"])
    assert resp.status_code == 403
    assert backend.connected == []  # nothing was fetched on her behalf


async def test_an_internal_address_creates_nothing(runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    backend = serve(runtime, HTML_A)
    resp = await add(org["kim"], t, "http://internal.test/admin")
    assert resp.status_code == 422 and resp.json()["code"] == "url_blocked"
    assert backend.connected == []
    listing = (await org["kim"].call("GET", "/documents", t)).json()
    assert (listing["items"] if isinstance(listing, dict) else listing) == []


async def test_the_feature_can_be_switched_off(runtime, org, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    serve(runtime, HTML_A)
    monkeypatch.setattr(get_settings(), "url_ingest_enabled", False)
    resp = await add(org["kim"], org["tenant"])
    assert resp.status_code == 403 and resp.json()["code"] == "url_ingest_disabled"


async def test_unsupported_pages_are_refused_with_a_reason(runtime, org) -> None:  # type: ignore[no-untyped-def]
    runtime.fetcher = Fetcher(
        settings(),
        resolver=resolver,
        inner=Scripted({PUBLIC: page(b"GIF89a", ctype="image/gif")}),
    )
    resp = await add(org["kim"], org["tenant"])
    assert resp.status_code == 422 and resp.json()["code"] == "unsupported_content_type"


async def test_no_database_connection_is_held_while_the_page_loads(  # type: ignore[no-untyped-def]
    engine: AsyncEngine, runtime, org
) -> None:
    seen: list[int] = []

    class Probe(Fetcher):
        async def fetch(self, url):  # type: ignore[no-untyped-def]
            seen.append(engine.pool.checkedout())  # type: ignore[attr-defined]
            return await super().fetch(url)

    runtime.fetcher = Probe(settings(), resolver=resolver, inner=Scripted({PUBLIC: page(HTML_A)}))
    assert (await add(org["kim"], org["tenant"])).status_code == 202
    assert seen == [0]


async def test_each_person_can_only_fetch_a_few_pages_at_once(runtime, org) -> None:  # type: ignore[no-untyped-def]
    serve(runtime, HTML_A)
    kim_id = uuid.UUID(await org["kim"].user_id())
    ingest_module._fetching[kim_id] = 3
    try:
        resp = await add(org["kim"], org["tenant"])
    finally:
        ingest_module._fetching.clear()
    assert resp.status_code == 429 and resp.json()["code"] == "too_many_fetches"
    assert (await add(org["kim"], org["tenant"])).status_code == 202


async def test_refresh_reports_unchanged_changed_and_reverted(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    kim = org["kim"]
    serve(runtime, HTML_A)
    first = (await add(kim, t)).json()
    doc = first["document_id"]
    await process_job(engine, runtime, t, uuid.UUID(first["job_id"]))

    same = (await kim.call("POST", f"/documents/{doc}/refresh-source", t)).json()
    assert same == {
        "changed": False,
        "version_number": 1,
        "is_current": True,
        "version_status": "ready",
        "upload": None,
    }

    serve(runtime, HTML_B)
    changed = (await kim.call("POST", f"/documents/{doc}/refresh-source", t)).json()
    assert changed["changed"] is True and changed["version_number"] == 2
    assert changed["is_current"] is False and changed["version_status"] == "pending"
    await process_job(engine, runtime, t, uuid.UUID(changed["upload"]["job_id"]))
    hits = (await kim.call("POST", "/search", t, json={"query": "annual leave days"})).json()
    assert "28 days" in hits["hits"][0]["text"]

    serve(runtime, HTML_A)  # the page went back to what it said before
    back = (await kim.call("POST", f"/documents/{doc}/refresh-source", t)).json()
    assert back == {
        "changed": False,
        "version_number": 1,
        "is_current": False,
        "version_status": "ready",
        "upload": None,
    }


async def test_refresh_needs_a_web_address_and_the_right_to_manage(runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    serve(runtime, HTML_A)
    doc = (await add(org["kim"], t)).json()["document_id"]
    resp = await org["emma"].call("POST", f"/documents/{doc}/refresh-source", t)
    assert resp.status_code in (403, 404)

    files = {"file": ("note.md", b"# Note\n\nHello there.\n", "text/markdown")}
    uploaded = (await org["kim"].call("POST", "/documents/upload", t, files=files)).json()
    resp2 = await org["kim"].call("POST", f"/documents/{uploaded['document_id']}/refresh-source", t)
    assert resp2.status_code == 422 and resp2.json()["code"] == "no_source_address"


async def test_the_saved_address_is_the_one_entered_and_readers_do_not_see_its_query(  # type: ignore[no-untyped-def]
    runtime, org
) -> None:
    t = org["tenant"]
    runtime.fetcher = Fetcher(
        settings(),
        resolver=resolver,
        inner=Scripted(
            {PUBLIC: redirect("http://good2.test/signed?token=secret"), PUBLIC2: page(HTML_A)}
        ),
    )
    entered = "http://good.test/latest?lang=en&key=k1"
    doc = (await add(org["kim"], t, entered)).json()["document_id"]
    mine = (await org["kim"].call("GET", f"/documents/{doc}/versions", t)).json()
    assert mine[0]["source_url"] == entered  # not the redirect target, which holds a token

    emma_id = await org["emma"].user_id()
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant]})
    theirs = (await org["emma"].call("GET", f"/documents/{doc}/versions", t)).json()
    assert theirs[0]["source_url"] == "http://good.test/latest"  # the query string is left out
    assert "key=k1" not in str(theirs) and "secret" not in str(theirs)
