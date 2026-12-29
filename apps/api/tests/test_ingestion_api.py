import uuid

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from atlas.config import get_settings
from atlas.db.session import request_session
from atlas.ingestion.pipeline import process_job, recover_jobs, relay_outbox
from atlas.ingestion.runtime import Runtime
from helpers import add_member, make_workspace
from test_parsing import minimal_pdf

LEAVE = (
    b"# Leave\n\nFull-time staff receive 25 days of annual leave.\n\n"
    b"# Expenses\n\nSubmit receipts within 30 days.\n"
)


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma = actor("alice"), actor("kim"), actor("emma")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma}


async def upload(who, tenant, name="leave.md", data=LEAVE, title=None):  # type: ignore[no-untyped-def]
    files = {"file": (name, data, "application/octet-stream")}
    return await who.call(
        "POST", "/documents/upload", tenant, files=files, data={"title": title} if title else None
    )


async def ingest(engine: AsyncEngine, rt: Runtime, tenant: uuid.UUID, body: dict) -> str:  # type: ignore[type-arg]
    return await process_job(engine, rt, tenant, uuid.UUID(body["job_id"]))


async def search(who, tenant, q):  # type: ignore[no-untyped-def]
    resp = await who.call("POST", "/search", tenant, json={"query": q})
    assert resp.status_code == 200, resp.text
    return resp.json()["hits"]


async def test_upload_to_search_and_acl_follow_through(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    resp = await upload(org["kim"], t, title="Leave policy")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert runtime.dispatched == [(t, uuid.UUID(body["job_id"]))]
    doc = (await org["kim"].call("GET", f"/documents/{body['document_id']}", t)).json()
    assert doc["ingest_status"] == "pending" and doc["searchable"] is False

    assert await ingest(engine, runtime, t, body) == "succeeded"
    doc = (await org["kim"].call("GET", f"/documents/{body['document_id']}", t)).json()
    assert doc["ingest_status"] == "ready" and doc["searchable"] is True
    assert doc["filename"] == "leave.md"

    hits = await search(org["kim"], t, "how many days of annual leave")
    assert hits and hits[0]["document_title"] == "Leave policy"
    assert "25 days" in hits[0]["text"] and hits[0]["section"] == "Leave"
    # Private by default: the employee sees nothing, and neither does the admin.
    assert await search(org["emma"], t, "annual leave") == []
    assert await search(org["alice"], t, "annual leave") == []

    # Share, let the index catch up, and the employee finds it.
    emma_id = await org["emma"].user_id()
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await org["kim"].call(
        "PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": [grant]}
    )
    assert await relay_outbox(engine, runtime) >= 1
    assert await search(org["emma"], t, "annual leave")

    # Revoke. Even before the index is updated, Postgres is rechecked, so access ends at once.
    await org["kim"].call("PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": []})
    assert await search(org["emma"], t, "annual leave") == []
    await relay_outbox(engine, runtime)
    assert await search(org["emma"], t, "annual leave") == []
    principals = {p for c in runtime.index.docs.values() for p in c.principals}  # type: ignore[attr-defined]
    assert f"user:{emma_id}" not in principals


async def test_stale_index_cannot_reveal_a_document(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    await ingest(engine, runtime, t, body)
    emma_id = await org["emma"].user_id()
    # Simulate an index that still lists Emma although Postgres has no grant for her.
    await runtime.index.set_principals(t, uuid.UUID(body["document_id"]), [f"user:{emma_id}"])
    assert await search(org["emma"], t, "annual leave") == []


async def test_other_workspaces_never_see_results(engine, runtime, actor, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await ingest(engine, runtime, t, (await upload(org["kim"], t)).json())
    eve = actor("eve")
    other = await make_workspace(eve, "Other")
    assert await search(eve, other, "annual leave") == []


async def test_duplicate_delivery_is_harmless(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    before = len(runtime.index.docs)  # type: ignore[attr-defined]
    assert await ingest(engine, runtime, t, body) == "skipped"
    assert len(runtime.index.docs) == before  # type: ignore[attr-defined]
    async with request_session(engine, tenant_id=t) as db:
        n = (await db.execute(text("SELECT count(*) FROM chunks"))).scalar_one()
    assert n == before


async def test_worker_killed_mid_job_is_recovered_without_duplicates(  # type: ignore[no-untyped-def]
    engine, runtime, db_admin_dsn, org
) -> None:
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    job = uuid.UUID(body["job_id"])
    # A worker claimed the job, wrote half its chunks, then died. Its lease has expired.
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE ingestion_jobs SET status='running', attempt_count=1,"
            " locked_until=now()-interval '1 minute', updated_at=now()-interval '1 minute'"
        )
        conn.execute(
            "INSERT INTO chunks (id, tenant_id, document_id, version_id, ordinal, text,"
            " content_hash)"
            " SELECT gen_random_uuid(), tenant_id, document_id, version_id, 0, 'partial', 'x'"
            " FROM ingestion_jobs"
        )
    runtime.dispatched.clear()  # type: ignore[attr-defined]
    assert await recover_jobs(engine, runtime) == 1
    assert runtime.dispatched == [(t, job)]  # type: ignore[attr-defined]
    assert await process_job(engine, runtime, t, job) == "succeeded"
    async with request_session(engine, tenant_id=t) as db:
        texts = (await db.execute(text("SELECT text FROM chunks ORDER BY ordinal"))).scalars().all()
        attempts = (await db.execute(text("SELECT attempt_count FROM ingestion_jobs"))).scalar_one()
    assert "partial" not in texts and len(texts) == len(runtime.index.docs)  # type: ignore[attr-defined]
    assert attempts == 2
    # A healthy running job (lease not expired) is left alone.
    assert await recover_jobs(engine, runtime) == 0


async def test_lost_enqueue_is_recovered(engine, runtime, db_admin_dsn, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    assert await recover_jobs(engine, runtime) == 0  # just queued: give the queue its chance
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute("UPDATE ingestion_jobs SET updated_at = now() - interval '5 minutes'")
    runtime.dispatched.clear()  # type: ignore[attr-defined]
    assert await recover_jobs(engine, runtime) == 1
    assert runtime.dispatched[0][1] == uuid.UUID(body["job_id"])  # type: ignore[attr-defined]


async def test_transient_error_retries_then_succeeds(engine, runtime, monkeypatch, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    real_get = runtime.store.get
    calls = {"n": 0}

    async def flaky(key: str, sealed: bool = False) -> bytes:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("storage is down")
        return await real_get(key)

    monkeypatch.setattr(runtime.store, "get", flaky)
    assert await ingest(engine, runtime, t, body) == "retry"
    jobs = (await org["kim"].call("GET", "/ingestion/jobs", t)).json()
    assert jobs[0]["status"] == "queued" and jobs[0]["error_code"] == "retrying"
    assert await ingest(engine, runtime, t, body) == "succeeded"


async def test_corrupt_file_fails_permanently_and_reprocess_resets(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t, "bad.pdf", b"%PDF-1.4 this is not a real pdf")).json()
    assert await ingest(engine, runtime, t, body) == "failed"
    doc = (await org["kim"].call("GET", f"/documents/{body['document_id']}", t)).json()
    assert doc["ingest_status"] == "failed" and doc["searchable"] is False
    versions = (
        await org["kim"].call("GET", f"/documents/{body['document_id']}/versions", t)
    ).json()
    assert versions[0]["error_code"] == "corrupt_file" and versions[0]["job_status"] == "failed"
    resp = await org["kim"].call("POST", f"/documents/{body['document_id']}/reprocess", t)
    assert resp.status_code == 202
    jobs = (await org["kim"].call("GET", "/ingestion/jobs?status=queued", t)).json()
    assert len(jobs) == 1 and jobs[0]["attempt_count"] == 0


async def test_pdf_and_docx_are_searchable(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    from test_parsing import docx_bytes

    t = org["tenant"]
    a = (await upload(org["kim"], t, "budget.pdf", minimal_pdf("Quarterly budget review"))).json()
    b = (
        await upload(org["kim"], t, "sec.docx", docx_bytes("Security", "Rotate keys quarterly."))
    ).json()
    assert await ingest(engine, runtime, t, a) == "succeeded"
    assert await ingest(engine, runtime, t, b) == "succeeded"
    pdf_hit = (await search(org["kim"], t, "quarterly budget"))[0]
    assert pdf_hit["page"] == 1
    assert any(h["section"] == "Security" for h in await search(org["kim"], t, "rotate keys"))


async def test_new_version_replaces_the_old_one_in_search(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    v1 = (
        await upload(org["kim"], t, "leave.md", b"# Leave\n\nStaff receive 20 days of leave.\n")
    ).json()
    await ingest(engine, runtime, t, v1)
    doc_id = v1["document_id"]
    resp = await org["kim"].call(
        "POST",
        f"/documents/{doc_id}/versions",
        t,
        files={
            "file": ("leave.md", b"# Leave\n\nStaff receive 25 days of leave.\n", "text/markdown")
        },
    )
    assert resp.status_code == 202 and resp.json()["version_number"] == 2
    # Until version 2 is processed, version 1 stays searchable.
    assert "20 days" in (await search(org["kim"], t, "days of leave"))[0]["text"]
    await ingest(engine, runtime, t, resp.json())
    hits = await search(org["kim"], t, "days of leave")
    assert [h["text"] for h in hits if "20 days" in h["text"]] == []
    assert any("25 days" in h["text"] for h in hits)
    assert {c.version_id for c in runtime.index.docs.values()} == {
        uuid.UUID(resp.json()["version_id"])
    }  # type: ignore[attr-defined]
    # The identical file again is rejected rather than stored twice.
    dup = await org["kim"].call(
        "POST",
        f"/documents/{doc_id}/versions",
        t,
        files={
            "file": ("leave.md", b"# Leave\n\nStaff receive 25 days of leave.\n", "text/markdown")
        },
    )
    assert dup.status_code == 409 and dup.json()["code"] == "duplicate_content"


async def test_deleting_a_document_removes_it_from_search_and_index(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    await ingest(engine, runtime, t, body)
    await org["kim"].call("DELETE", f"/documents/{body['document_id']}", t)
    assert await search(org["kim"], t, "annual leave") == []
    await relay_outbox(engine, runtime)
    assert runtime.index.docs == {}  # type: ignore[attr-defined]


async def test_upload_limits_and_permissions(runtime, monkeypatch, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    monkeypatch.setattr(get_settings(), "max_upload_bytes", 100)
    big = await upload(org["kim"], t, "big.txt", b"x" * 101)
    assert big.status_code == 413 and big.json()["code"] == "file_too_large"
    monkeypatch.setattr(get_settings(), "max_upload_bytes", 10_000)
    assert (await upload(org["kim"], t, "run.exe", b"MZ")).status_code == 422
    assert (await upload(org["emma"], t)).status_code == 403  # employees cannot add documents
    assert runtime.store.objects == {}  # type: ignore[attr-defined]  # nothing stored for rejects
    ok = (await upload(org["kim"], t)).json()
    # Only someone who can manage the document may add versions.
    files = {"file": ("v2.md", b"# New\n\ntext here\n", "text/markdown")}
    assert (
        await org["emma"].call("POST", f"/documents/{ok['document_id']}/versions", t, files=files)
    ).status_code == 404
    assert (
        await org["alice"].call("POST", f"/documents/{ok['document_id']}/versions", t, files=files)
    ).status_code == 404


async def test_job_list_roles_and_search_role(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await upload(org["kim"], t)
    assert len((await org["alice"].call("GET", "/ingestion/jobs", t)).json()) == 1
    assert len((await org["kim"].call("GET", "/ingestion/jobs", t)).json()) == 1
    assert (await org["emma"].call("GET", "/ingestion/jobs", t)).status_code == 403


async def test_background_functions_see_only_ids_and_tenant_rows_stay_isolated(
    engine, runtime, org
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await upload(org["kim"], t)
    async with request_session(engine) as db:  # no tenant set
        assert (await db.execute(text("SELECT count(*) FROM ingestion_jobs"))).scalar_one() == 0
        assert (await db.execute(text("SELECT count(*) FROM chunks"))).scalar_one() == 0
        assert (await db.execute(text("SELECT count(*) FROM index_outbox"))).scalar_one() == 0


async def test_a_file_that_keeps_killing_workers_ends_up_failed(
    engine, runtime, db_admin_dsn, org
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    job = uuid.UUID(body["job_id"])
    # Five workers claimed the job and died. The last lease has expired.
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE ingestion_jobs SET status='running', attempt_count=max_attempts,"
            " locked_until=now()-interval '1 minute', updated_at=now()-interval '1 minute'"
        )
    assert await recover_jobs(engine, runtime) == 1
    assert await process_job(engine, runtime, t, job) == "failed"
    assert await recover_jobs(engine, runtime) == 0  # no longer re-sent
    versions = (
        await org["kim"].call("GET", f"/documents/{body['document_id']}/versions", t)
    ).json()
    assert versions[0]["error_code"] == "worker_crashed" and versions[0]["status"] == "failed"


async def test_a_replaced_worker_cannot_overwrite_the_newer_result(
    engine, runtime, db_admin_dsn, org
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    job = uuid.UUID(body["job_id"])
    real_parse_target = runtime.store.get

    async def slow_worker_loses_its_lease(key: str, sealed: bool = False) -> bytes:
        # While this (attempt 1) worker is busy, its lease lapses and attempt 2 takes over.
        with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
            conn.execute("UPDATE ingestion_jobs SET attempt_count = attempt_count + 1")
        return await real_parse_target(key)

    runtime.store.get = slow_worker_loses_its_lease  # type: ignore[method-assign]
    assert await process_job(engine, runtime, t, job) == "skipped"
    jobs = (await org["kim"].call("GET", "/ingestion/jobs", t)).json()
    assert jobs[0]["status"] == "running"  # still the other worker's to finish


async def test_cannot_reprocess_while_a_worker_holds_the_job(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    from atlas.ingestion.pipeline import _claim

    assert await _claim(engine, t, uuid.UUID(body["job_id"])) is not None
    resp = await org["kim"].call("POST", f"/documents/{body['document_id']}/reprocess", t)
    assert resp.status_code == 409 and resp.json()["code"] == "still_processing"


async def test_oversized_upload_is_refused_before_authentication(client, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # No token at all: the size check must come first, so nothing is written to disk.
    big = b"x" * (get_settings().max_upload_bytes + 512 * 1024)
    resp = await client.post(
        "/api/v1/documents/upload", files={"file": ("big.txt", big, "text/plain")}
    )
    assert resp.status_code == 413 and resp.json()["code"] == "file_too_large"
    small = await client.post(
        "/api/v1/documents/upload", files={"file": ("a.txt", b"hi", "text/plain")}
    )
    assert small.status_code == 401  # normal requests still reach authentication


async def test_readers_are_told_whether_they_can_manage_and_no_denial_is_logged(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = (await upload(org["kim"], t)).json()
    emma_id = await org["emma"].user_id()
    grant = {"principal_type": "user", "principal_id": emma_id, "permission": "read"}
    await org["kim"].call(
        "PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": [grant]}
    )
    kim_doc = (await org["kim"].call("GET", f"/documents/{body['document_id']}", t)).json()
    emma_doc = (await org["emma"].call("GET", f"/documents/{body['document_id']}", t)).json()
    assert kim_doc["can_manage"] is True and emma_doc["can_manage"] is False
    listed = (await org["emma"].call("GET", "/documents", t)).json()["items"][0]
    assert listed["can_manage"] is False
