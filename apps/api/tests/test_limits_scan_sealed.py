"""Upload limits, personal data hints, scanning before parsing, encrypted files and the audit
export (version 0.7.1)."""

# ruff: noqa: F811  (org is a fixture imported from another test module)

import asyncio
import base64
import csv
import io

import psycopg

from atlas import purge
from atlas.config import get_settings
from atlas.ingestion import pipeline, sealed
from test_ingestion_api import LEAVE, ingest, org, upload  # noqa: F401  (org is a fixture)
from test_scanning import stand_in

PERSONAL = b"# Contacts\n\nWrite to a.person@example.test or call +91 98450 12345.\n"


def sql(dsn, statement, *args):  # type: ignore[no-untyped-def]
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.execute(statement, args)
        return cur.fetchall() if cur.description else []


async def settings(o, **extra):  # type: ignore[no-untyped-def]
    body = {"answers_per_user_hour": 100, "answers_per_tenant_day": 1000, **extra}
    r = await o["alice"].call("PUT", "/admin/settings", o["tenant"], json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def test_the_document_limit_counts_deleted_ones_until_they_are_purged(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    await settings(org, max_documents=1)
    first = (await upload(org["kim"], t)).json()
    full = await upload(org["kim"], t, name="two.md", data=b"# Two\n\nsecond")
    assert full.status_code == 409 and full.json()["code"] == "workspace_full"
    assert list(runtime.store.objects) == [
        f"{t}/{first['document_id']}/{first['version_id']}/original"
    ]
    listed = (await org["kim"].call("GET", "/documents", t)).json()["items"]
    assert [d["id"] for d in listed] == [first["document_id"]]

    path = f"/documents/{first['document_id']}"
    assert (await org["kim"].call("DELETE", path, t)).status_code == 204
    assert (await upload(org["kim"], t, name="two.md", data=b"# Two\n\n2")).status_code == 409
    assert (await org["kim"].call("POST", path + "/purge", t)).status_code == 202
    assert await purge.purge_due(engine, runtime, "") == 1
    assert (await upload(org["kim"], t, name="two.md", data=b"# Two\n\n2")).status_code == 202


async def test_the_storage_limit_counts_every_version(runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await settings(org, max_storage_mb=1)
    big = b"x" * (600 * 1024)
    first = await upload(org["kim"], t, name="a.txt", data=big)
    assert first.status_code == 202, first.text
    path = f"/documents/{first.json()['document_id']}/versions"
    again = await org["kim"].call("POST", path, t, files={"file": ("a.txt", big + b"y")})
    assert again.status_code == 409 and again.json()["code"] == "workspace_full"
    assert len(runtime.store.objects) == 1
    shown = await settings(org)
    assert shown["documents_used"] == 1 and shown["storage_used_mb"] == 1


async def test_two_uploads_cannot_both_take_the_last_place(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await settings(org, max_documents=1)
    got = await asyncio.gather(
        *(upload(org["kim"], t, name=f"{i}.md", data=f"# {i}\n\ntext".encode()) for i in range(4))
    )
    assert sorted(r.status_code for r in got) == [202, 409, 409, 409]


async def test_only_an_admin_sets_the_limits(org) -> None:  # type: ignore[no-untyped-def]
    body = {"answers_per_user_hour": 1, "answers_per_tenant_day": 1, "max_documents": 5}
    r = await org["kim"].call("PUT", "/admin/settings", org["tenant"], json=body)
    assert r.status_code == 403


async def test_personal_data_hints_are_for_managers_only(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t, name="contacts.md", data=PERSONAL)).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    path = f"/documents/{body['document_id']}"
    mine = (await org["kim"].call("GET", path, t)).json()
    assert mine["personal_data"] == {"email": 1, "phone": 1}
    grants = [
        {
            "principal_type": "user",
            "principal_id": await org["emma"].user_id(),
            "permission": "read",
        }
    ]
    r = await org["kim"].call("PUT", path + "/acl", t, json={"grants": grants})
    assert r.status_code == 200, r.text
    assert (await org["emma"].call("GET", path, t)).json()["personal_data"] is None


def use_scanner(runtime, address: str) -> None:  # type: ignore[no-untyped-def]
    runtime.settings = get_settings().model_copy(update={"clamav_address": address})


async def test_an_infected_file_never_reaches_the_parser(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, monkeypatch
) -> None:
    async def parsed(*a: object, **k: object) -> None:
        raise AssertionError("the parser was given an infected file")

    monkeypatch.setattr(pipeline, "parse_document", parsed)
    t = org["tenant"]
    server = await stand_in(b"stream: Eicar-Test-Signature FOUND\0", [])
    async with server:
        use_scanner(runtime, f"127.0.0.1:{server.sockets[0].getsockname()[1]}")
        body = (await upload(org["kim"], t)).json()
        assert await ingest(engine, runtime, t, body) == "failed"
    path = f"/documents/{body['document_id']}"
    doc = (await org["kim"].call("GET", path, t)).json()
    assert doc["ingest_status"] == "failed" and doc["searchable"] is False
    got = await org["kim"].call("GET", path + "/file", t, params={"version": body["version_id"]})
    assert got.status_code == 404
    found = sql(
        db_admin_dsn,
        "SELECT detail->>'signature' FROM audit_events WHERE action = 'document.malware_rejected'",
    )
    assert found == [("Eicar-Test-Signature",)]
    code = sql(db_admin_dsn, "SELECT error_code FROM ingestion_jobs")
    assert code == [("malware",)]


async def test_a_file_rejected_on_a_second_reading_stops_being_served(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"  # before the scanner knew it
    path = f"/documents/{body['document_id']}"
    again = await org["kim"].call("POST", path + "/reprocess", t)
    assert again.status_code == 202, again.text

    server = await stand_in(b"stream: Eicar-Test-Signature FOUND\0", [])
    async with server:
        use_scanner(runtime, f"127.0.0.1:{server.sockets[0].getsockname()[1]}")
        assert await ingest(engine, runtime, t, again.json()) == "failed"
    doc = (await org["kim"].call("GET", path, t)).json()
    assert doc["searchable"] is False
    got = await org["kim"].call("GET", path + "/file", t, params={"version": body["version_id"]})
    assert got.status_code == 404
    found = await org["kim"].call("POST", "/search", t, json={"query": "annual leave days"})
    assert found.json()["hits"] == []
    assert (await org["kim"].call("GET", path + "/text", t)).status_code in (404, 409)


async def test_a_hold_keeps_the_passages_of_a_rejected_file(
    engine, runtime, org, db_admin_dsn
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    path = f"/documents/{body['document_id']}"
    again = await org["kim"].call("POST", path + "/reprocess", t)
    server = await stand_in(b"stream: Eicar-Test-Signature FOUND\0", [])
    async with server:
        use_scanner(runtime, f"127.0.0.1:{server.sockets[0].getsockname()[1]}")
        assert await ingest(engine, runtime, t, again.json()) == "failed"
    use_scanner(runtime, "")
    passages = "SELECT id FROM chunks ORDER BY id"
    before = sql(db_admin_dsn, passages)
    assert before
    await settings(org, held=True)
    sql(db_admin_dsn, "UPDATE ingestion_jobs SET status = 'queued', attempt_count = 0")
    assert await ingest(engine, runtime, t, again.json()) == "waiting"
    assert sql(db_admin_dsn, passages) == before


async def test_a_queued_file_waits_for_the_right_key(engine, runtime, org, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    inner = runtime.store
    runtime.store = sealed.SealedStore(inner, base64.b64encode(b"k" * 32).decode())
    body = (await upload(org["kim"], t)).json()
    runtime.store = sealed.SealedStore(inner, base64.b64encode(b"x" * 32).decode())
    for _ in range(4):
        assert await ingest(engine, runtime, t, body) == "waiting"
    row = sql(db_admin_dsn, "SELECT status, attempt_count, error_code FROM ingestion_jobs")
    assert row == [("queued", 0, "waiting_for_storage_key")]
    runtime.store = sealed.SealedStore(inner, base64.b64encode(b"k" * 32).decode())
    assert await ingest(engine, runtime, t, body) == "succeeded"


async def test_an_empty_document_counts_and_is_limited_too(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await settings(org, max_documents=1)
    one = await org["kim"].call("POST", "/documents", t, json={"title": "one"})
    assert one.status_code == 201, one.text
    two = await org["kim"].call("POST", "/documents", t, json={"title": "two"})
    assert two.status_code == 409 and two.json()["code"] == "workspace_full"


async def test_a_file_waits_for_a_scanner_that_is_down(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn
) -> None:
    t = org["tenant"]
    use_scanner(runtime, "127.0.0.1:1")
    body = (await upload(org["kim"], t)).json()
    for _ in range(5):  # more often than a failing job is tried
        assert await ingest(engine, runtime, t, body) == "waiting"
    row = sql(db_admin_dsn, "SELECT status, attempt_count, error_code FROM ingestion_jobs")
    assert row == [("queued", 0, "waiting_for_scanner")]

    server = await stand_in(b"stream: OK\0", [])
    async with server:
        use_scanner(runtime, f"127.0.0.1:{server.sockets[0].getsockname()[1]}")
        assert await ingest(engine, runtime, t, body) == "succeeded"


async def test_files_are_stored_encrypted_and_a_plain_swap_is_refused(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn
) -> None:
    t = org["tenant"]
    inner = runtime.store
    runtime.store = sealed.SealedStore(inner, base64.b64encode(b"k" * 32).decode())
    body = (await upload(org["kim"], t)).json()
    key = f"{t}/{body['document_id']}/{body['version_id']}/original"
    assert LEAVE not in inner.objects[key] and inner.objects[key].startswith(sealed.MAGIC)
    assert sql(db_admin_dsn, "SELECT sealed FROM document_versions") == [(True,)]
    assert await ingest(engine, runtime, t, body) == "succeeded"
    path = f"/documents/{body['document_id']}/file"
    got = await org["kim"].call("GET", path, t, params={"version": body["version_id"]})
    assert got.status_code == 200 and got.content == LEAVE

    inner.objects[key] = b"# Not what was uploaded"
    try:
        swapped = await org["kim"].call("GET", path, t, params={"version": body["version_id"]})
        assert swapped.status_code == 500 and b"Not what" not in swapped.content
    except sealed.Unsealed:
        pass  # the test transport re-raises what a server would answer with a 500


async def test_the_audit_export_is_safe_to_open_and_recorded(org, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    sql(
        db_admin_dsn,
        "INSERT INTO audit_events (tenant_id, action, resource_type, resource_id, outcome,"
        " correlation_id, detail) VALUES (%s, 'x.test', '=2+2', '@cmd', 'success', ' -1', '{}')",
        t,
    )
    r = await org["alice"].call("GET", "/admin/audit-events.csv", t)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"].startswith("attachment")
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    odd = next(x for x in rows if x["action"] == "x.test")
    assert (odd["resource_type"], odd["resource_id"], odd["reference"]) == (
        "'=2+2",
        "'@cmd",
        "' -1",
    )
    events = (await org["alice"].call("GET", "/admin/audit-events?action=audit.export", t)).json()
    assert events["items"][0]["detail"]["rows"] == len(rows)
    for who in ("kim", "emma"):
        assert (await org[who].call("GET", "/admin/audit-events.csv", t)).status_code == 403
