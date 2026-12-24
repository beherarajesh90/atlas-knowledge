"""GET /documents/{id}/text shows what was read from a file, to the people who may read it."""

import uuid

import pytest

from helpers import add_member, make_workspace
from test_ingestion_api import ingest, upload
from test_parsers_formats import pptx_bytes

LEAVE = (
    b"# Leave\n\nFull-time staff receive 25 days of annual leave.\n\n"
    b"# Expenses\n\nSubmit receipts within 30 days.\n"
)


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma, audrey, eve = (actor(n) for n in ("alice", "kim", "emma", "audrey", "eve"))
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, audrey, "audrey@example.test", "auditor")
    other = await make_workspace(eve, "Other")
    return {
        "tenant": tenant,
        "other": other,
        "alice": alice,
        "kim": kim,
        "emma": emma,
        "audrey": audrey,
        "eve": eve,
    }


async def ready(engine, runtime, org, name="leave.md", data=LEAVE):  # type: ignore[no-untyped-def]
    body = (await upload(org["kim"], org["tenant"], name, data)).json()
    assert await ingest(engine, runtime, org["tenant"], body) == "succeeded"
    return body


async def text_of(who, tenant, doc, **params):  # type: ignore[no-untyped-def]
    return await who.call("GET", f"/documents/{doc}/text", tenant, params=params)


async def test_the_owner_sees_the_passages_in_order(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    resp = await text_of(org["kim"], org["tenant"], body["document_id"])
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["version_number"] == 1 and out["filename"] == "leave.md"
    assert out["locator"] == "section" and out["total"] == 2
    assert [p["section"] for p in out["passages"]] == ["Leave", "Expenses"]
    assert [p["ordinal"] for p in out["passages"]] == [0, 1]
    assert "25 days" in out["passages"][0]["text"]


async def test_paging(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    resp = await text_of(org["kim"], org["tenant"], body["document_id"], offset=1, limit=1)
    out = resp.json()
    assert out["total"] == 2 and [p["section"] for p in out["passages"]] == ["Expenses"]
    assert (
        await text_of(org["kim"], org["tenant"], body["document_id"], limit=0)
    ).status_code == 422


async def test_slides_are_labelled_as_slides(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org, "deck.pptx", pptx_bytes())
    out = (await text_of(org["kim"], org["tenant"], body["document_id"])).json()
    assert out["locator"] == "slide" and out["passages"][0]["page"] == 1


async def test_a_new_version_replaces_the_text(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await ready(engine, runtime, org)
    files = {"file": ("leave.md", LEAVE.replace(b"25", b"28"), "text/markdown")}
    v2 = (
        await org["kim"].call("POST", f"/documents/{body['document_id']}/versions", t, files=files)
    ).json()
    # Until version 2 is ready, the readable text is still version 1.
    assert (await text_of(org["kim"], t, body["document_id"])).json()["version_number"] == 1
    await ingest(engine, runtime, t, v2)
    out = (await text_of(org["kim"], t, body["document_id"])).json()
    assert out["version_number"] == 2 and "28 days" in out["passages"][0]["text"]


async def test_nothing_to_show_before_processing_finishes(runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = (await upload(org["kim"], org["tenant"])).json()
    resp = await text_of(org["kim"], org["tenant"], body["document_id"])
    assert resp.status_code == 409 and resp.json()["code"] == "not_ready"


async def test_only_people_who_may_read_the_document_can_see_its_text(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    doc = (await ready(engine, runtime, org))["document_id"]

    # Private by default: not the employee, and not the admin either, whatever their role.
    for who in ("emma", "alice"):
        assert (await text_of(org[who], t, doc)).status_code == 404, who
    # An auditor never reads content.
    assert (await text_of(org["audrey"], t, doc)).status_code == 404
    # Someone in another workspace, using this workspace's id and then their own.
    assert (await text_of(org["eve"], t, doc)).status_code in (403, 404)
    assert (await text_of(org["eve"], org["other"], doc)).status_code == 404

    # Share with Emma: she can read it. Revoke: she cannot, straight away.
    emma_id = await org["emma"].user_id()
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant]})
    assert (await text_of(org["emma"], t, doc)).status_code == 200
    await org["kim"].call("PUT", f"/documents/{doc}/acl", t, json={"grants": []})
    assert (await text_of(org["emma"], t, doc)).status_code == 404


async def test_a_deleted_document_has_no_text(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = (await ready(engine, runtime, org))["document_id"]
    assert (await org["kim"].call("DELETE", f"/documents/{doc}", t)).status_code == 204
    assert (await text_of(org["kim"], t, doc)).status_code == 404
    assert (await text_of(org["kim"], t, str(uuid.uuid4()))).status_code == 404


# ---------- recognised text ----------

pytest.importorskip("rapidocr")
from PIL import Image  # noqa: E402

import atlas.ingestion.parsers as parsers  # noqa: E402
from atlas.db.session import request_session  # noqa: E402
from atlas.ingestion.parsers import ParseError  # noqa: E402
from test_ocr import SENTENCE, encode, merge, scan_pdf, text_image  # noqa: E402
from test_parsing import minimal_pdf  # noqa: E402


async def test_recognised_text_is_labelled_in_the_view_in_search_and_in_the_source(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    body = await ready(engine, runtime, org, "board.png", encode(text_image([SENTENCE]), "PNG"))
    doc = body["document_id"]
    out = (await text_of(org["kim"], t, doc)).json()
    assert out["locator"] == "image" and out["passages"][0]["extraction"] == "ocr"
    assert "180" in out["passages"][0]["text"] and out["notes"] == []

    hits = (
        await org["kim"].call("POST", "/search", t, json={"query": "hotel limit per night"})
    ).json()
    assert hits["hits"][0]["extraction"] == "ocr"
    chunk = hits["hits"][0]["chunk_id"]
    passage = (await org["kim"].call("GET", f"/sources/{chunk}", t)).json()
    assert passage["extraction"] == "ocr"

    # Text read directly is not labelled.
    plain = await ready(engine, runtime, org)
    direct = (await text_of(org["kim"], t, plain["document_id"])).json()
    assert direct["passages"][0]["extraction"] is None


async def test_pages_that_could_not_be_read_are_named(engine, runtime, org, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def fail(mime: str, data: bytes, pages: list[int]):  # type: ignore[no-untyped-def]
        raise ParseError("corrupt_file", "bad")

    monkeypatch.setattr(parsers, "read_scans", fail)
    pdf = merge(
        minimal_pdf("A readable digital page with enough words in it."),
        scan_pdf([Image.new("RGB", (60, 80), "white")] * 2),
    )
    body = await ready(engine, runtime, org, "mixed.pdf", pdf)
    out = (await text_of(org["kim"], org["tenant"], body["document_id"])).json()
    assert out["notes"] == ["Pages 2 to 3 could not be read."]
    versions = (
        await org["kim"].call("GET", f"/documents/{body['document_id']}/versions", org["tenant"])
    ).json()
    assert versions[0]["notes"] == out["notes"]


async def test_files_read_by_an_older_parser_are_flagged_for_processing_again(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    body = await ready(engine, runtime, org)
    path = f"/documents/{body['document_id']}/versions"
    assert (await org["kim"].call("GET", path, t)).json()[0]["parser_outdated"] is False
    async with request_session(engine, tenant_id=t) as db:
        from sqlalchemy import text

        await db.execute(text("UPDATE document_versions SET parser_version = 'parsers-2'"))
    # A Markdown file has nothing a newer reader could add, so it is not flagged.
    assert (await org["kim"].call("GET", path, t)).json()[0]["parser_outdated"] is False
    pdf = await ready(
        engine, runtime, org, "old.pdf", minimal_pdf("A readable page with enough words.")
    )
    async with request_session(engine, tenant_id=t) as db:
        await db.execute(text("UPDATE document_versions SET parser_version = 'parsers-2'"))
    path = f"/documents/{pdf['document_id']}/versions"
    assert (await org["kim"].call("GET", path, t)).json()[0]["parser_outdated"] is True


async def test_processing_again_never_lets_an_old_citation_point_at_different_text(  # type: ignore[no-untyped-def]
    engine, runtime, org, monkeypatch
) -> None:
    """A scanned page read for the first time moves every later passage. The id of a passage
    that now says something else must not stay valid, in the database or in the index."""
    t = org["tenant"]

    def nothing_read(mime: str, data: bytes, pages: list[int]):  # type: ignore[no-untyped-def]
        raise ParseError("corrupt_file", "bad")

    pdf = merge(
        scan_pdf([text_image(["Scanned first page says the vault code is 5512 today."])]),
        minimal_pdf("Digital second page about the parking rules for staff."),
    )
    with monkeypatch.context() as m:
        m.setattr(parsers, "read_scans", nothing_read)
        body = await ready(engine, runtime, org, "mixed.pdf", pdf)
    doc = body["document_id"]
    before = (await text_of(org["kim"], t, doc)).json()["passages"]
    assert len(before) == 1 and "parking" in before[0]["text"]
    hits = (await org["kim"].call("POST", "/search", t, json={"query": "parking rules"})).json()
    old_id = hits["hits"][0]["chunk_id"]

    assert (await org["kim"].call("POST", f"/documents/{doc}/reprocess", t)).status_code == 202
    assert await ingest(engine, runtime, t, body) == "succeeded"

    after = (await text_of(org["kim"], t, doc)).json()["passages"]
    assert [p["extraction"] for p in after] == ["ocr", None]
    # The old id belonged to ordinal 0, which now holds the scanned page.
    assert (await org["kim"].call("GET", f"/sources/{old_id}", t)).status_code == 404
    assert old_id not in {i for i in runtime.index.docs}  # type: ignore[attr-defined]
    hits = (await org["kim"].call("POST", "/search", t, json={"query": "parking rules"})).json()
    assert hits["hits"][0]["chunk_id"] != old_id and "parking" in hits["hits"][0]["text"]
