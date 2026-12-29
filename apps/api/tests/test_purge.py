"""Purging deleted documents, legal holds and retention: what goes, what stays, and what a hold
stops."""

# ruff: noqa: F811

import asyncio
import json
import uuid

import psycopg
import pytest
from sqlalchemy import text

from atlas import purge, purge_replay
from atlas.db.session import request_session
from test_answers import QUESTION, ask, doc_ready, org  # noqa: F401  (org is a fixture)
from test_ingestion_api import ingest, upload


@pytest.fixture
async def shop(engine, runtime, org):  # type: ignore[no-untyped-def]
    """A policy kim owns and emma can read."""
    doc = await doc_ready(engine, runtime, org, share_with=org["emma"], name="secret-leave.md")
    return {**org, "doc": doc["document_id"]}


def sql(dsn, statement, *args):  # type: ignore[no-untyped-def]
    """As the superuser, which row-level security does not limit."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.execute(statement, args)
        return cur.fetchall() if cur.description else []


async def settings(o, **extra):  # type: ignore[no-untyped-def]
    body = {"answers_per_user_hour": 100, "answers_per_tenant_day": 1000, **extra}
    r = await o["alice"].call("PUT", "/admin/settings", o["tenant"], json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def delete(o, who="kim", purge_now=False):  # type: ignore[no-untyped-def]
    path = f"/documents/{o['doc']}" + ("?purge=true" if purge_now else "")
    return await o[who].call("DELETE", path, o["tenant"])


async def hold(o, on=True, who="alice"):  # type: ignore[no-untyped-def]
    return await o[who].call("PUT", f"/documents/{o['doc']}/hold", o["tenant"], json={"held": on})


async def run(engine, runtime, ledger=""):  # type: ignore[no-untyped-def]
    return await purge.purge_due(engine, runtime, ledger)


async def deletions(o, who="alice"):  # type: ignore[no-untyped-def]
    r = await o[who].call("GET", "/admin/deletions", o["tenant"])
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_purge_leaves_nothing_of_the_document(shop, engine, runtime, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    t, doc = shop["tenant"], uuid.UUID(shop["doc"])
    theirs = (await ask(shop["emma"], t)).json()  # another person's private conversation
    assert theirs["status"] == "complete" and "25 days" in theirs["text"]
    await shop["emma"].call(
        "PUT", f"/messages/{theirs['message_id']}/feedback", t, json={"rating": -1, "share": True}
    )
    r = await shop["kim"].call(
        "POST",
        "/test-cases",
        t,
        json={"question": "q", "expected": "25", "document_ids": [str(doc)]},
    )
    assert r.status_code == 201, r.text
    assert await runtime.store.list(f"{t}/{doc}/")

    assert (await delete(shop, purge_now=True)).status_code == 204
    assert await run(engine, runtime) == 1

    assert await purge.leftovers(engine, runtime, t, doc) == []
    assert not await runtime.store.list(f"{t}/{doc}/")
    assert sql(db_admin_dsn, "SELECT title FROM documents") == [("Deleted document",)]
    for table in (
        "chunks",
        "document_versions",
        "ingestion_jobs",
        "feedback_reports",
        "eval_cases",
    ):
        assert sql(db_admin_dsn, f"SELECT count(*) FROM {table}") == [(0,)], table
    said = sql(db_admin_dsn, "SELECT role, content FROM messages ORDER BY seq")
    assert said == [
        ("user", QUESTION),  # emma's own words stay
        ("assistant", "[Removed: a document behind this answer was deleted.]"),
    ]
    again = await shop["emma"].call("GET", f"/conversations/{theirs['conversation_id']}", t)
    assert again.status_code == 200 and "25 days" not in again.text

    out = await deletions(shop)
    assert out["waiting"] == []
    (record,) = out["records"]
    assert record["document_id"] == str(doc) and record["checked"] is True
    events = (await shop["alice"].call("GET", "/admin/audit-events", t)).text
    assert "document.purge" in events and "secret-leave" not in events
    assert await run(engine, runtime) == 0  # done is done


async def test_nothing_is_purged_before_its_time(shop, engine, runtime, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    assert (await delete(shop)).status_code == 204
    assert await run(engine, runtime) == 0
    (waiting,) = (await deletions(shop))["waiting"]
    assert waiting["held"] is False and waiting["purge_from"] > waiting["deleted_at"]
    await settings(shop, purge_after_days=3)
    sql(db_admin_dsn, "UPDATE documents SET deleted_at = now() - interval '2 days'")
    assert await run(engine, runtime) == 0
    sql(db_admin_dsn, "UPDATE documents SET deleted_at = now() - interval '4 days'")
    assert await run(engine, runtime) == 1


async def test_who_may_purge_at_once(shop, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    t = shop["tenant"]
    path = f"/documents/{shop['doc']}"
    grant = {
        "principal_type": "user",
        "principal_id": await shop["emma"].user_id(),
        "permission": "manage",
    }
    assert (
        await shop["kim"].call("PUT", f"{path}/acl", t, json={"grants": [grant]})
    ).status_code == 200
    assert (await delete(shop, "emma", purge_now=True)).status_code == 403  # manages, not owner
    assert (await delete(shop, "emma")).status_code == 204
    assert (await shop["emma"].call("POST", f"{path}/purge", t)).status_code == 404
    assert (await shop["emma"].call("GET", "/admin/deletions", t)).status_code == 403
    assert (await shop["kim"].call("POST", f"{path}/purge", t)).status_code == 202
    assert await run(engine, runtime) == 1
    assert (await shop["alice"].call("POST", f"{path}/purge", t)).status_code == 404  # gone


async def test_a_held_document_is_neither_changed_nor_destroyed(  # type: ignore[no-untyped-def]
    shop, engine, runtime, db_admin_dsn
) -> None:
    t, path = shop["tenant"], f"/documents/{shop['doc']}"
    for who in ("kim", "emma"):
        assert (await hold(shop, who=who)).status_code == 403
    assert (await hold(shop)).status_code == 204
    assert (await shop["kim"].call("GET", path, t)).json()["held"] is True
    refused = [
        await delete(shop),
        await delete(shop, purge_now=True),
        await shop["kim"].call(
            "POST",
            f"{path}/versions",
            t,
            files={"file": ("n.md", b"# New\n\nText.\n", "text/markdown")},
        ),
        await shop["kim"].call("POST", f"{path}/reprocess", t),
    ]
    assert [(r.status_code, r.json()["code"]) for r in refused] == [(409, "on_hold")] * 4
    assert (await hold(shop, False)).status_code == 204

    # A hold put on a document that was already deleted stops its purge.
    assert (await delete(shop)).status_code == 204
    sql(db_admin_dsn, "UPDATE documents SET deleted_at = now() - interval '30 days'")
    assert (await hold(shop)).status_code == 204
    r = await shop["alice"].call("POST", f"{path}/purge", t)
    assert r.status_code == 409
    assert await run(engine, runtime) == 0
    assert sql(db_admin_dsn, "SELECT count(*) FROM document_versions") == [(1,)]
    assert (await hold(shop, False)).status_code == 204
    assert await run(engine, runtime) == 1


async def test_a_workspace_hold_stops_every_way_of_destroying(  # type: ignore[no-untyped-def]
    shop, engine, runtime, db_admin_dsn
) -> None:
    t = shop["tenant"]
    talk = (await ask(shop["emma"], t)).json()["conversation_id"]
    second = await doc_ready(engine, runtime, shop, name="b.md", data=b"# B\n\nTwo.\n", title="B")
    r = await shop["kim"].call("DELETE", f"/documents/{second['document_id']}", t)
    assert r.status_code == 204
    assert (await settings(shop, held=True, retention_days=30))["held"] is True
    sql(db_admin_dsn, "UPDATE conversations SET updated_at = now() - interval '90 days'")
    sql(db_admin_dsn, "UPDATE documents SET deleted_at = now() - interval '90 days'")

    assert (await delete(shop)).status_code == 409
    assert (await shop["emma"].call("DELETE", f"/conversations/{talk}", t)).status_code == 409
    assert await run(engine, runtime) == 0
    assert await purge.apply_retention(engine) == 0
    with pytest.raises(Exception, match="may not be purged"):
        async with request_session(engine, tenant_id=t) as db:
            await db.execute(
                text("SELECT atlas_purge_answers(app_tenant(), :d)"), {"d": second["document_id"]}
            )

    assert (await settings(shop, held=False))["retention_days"] == 30
    assert await run(engine, runtime) == 1
    assert await purge.apply_retention(engine) == 1


async def test_retention_removes_only_old_conversations(shop, engine, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    t = shop["tenant"]
    old = (await ask(shop["emma"], t)).json()["conversation_id"]
    new = (await ask(shop["emma"], t)).json()["conversation_id"]
    sql(
        db_admin_dsn,
        "UPDATE conversations SET updated_at = now() - interval '40 days' WHERE id = %s",
        old,
    )
    assert await purge.apply_retention(engine) == 0  # 0 days keeps everything
    await settings(shop, retention_days=30)
    assert await purge.apply_retention(engine) == 1
    listed = (await shop["emma"].call("GET", "/conversations", t)).json()["items"]
    assert [c["id"] for c in listed] == [new]


@pytest.mark.parametrize("how", ["by hand", "by retention"])
async def test_a_typed_comment_goes_with_its_conversation(shop, engine, db_admin_dsn, how) -> None:  # type: ignore[no-untyped-def]
    t = shop["tenant"]
    answer = (await ask(shop["emma"], t)).json()
    path = f"/messages/{answer['message_id']}/feedback"
    body = {"rating": -1, "comment": "my own words"}
    assert (await shop["emma"].call("PUT", path, t, json=body)).status_code == 204
    if how == "by hand":
        r = await shop["emma"].call("DELETE", f"/conversations/{answer['conversation_id']}", t)
        assert r.status_code == 204
    else:
        await settings(shop, retention_days=1)
        sql(db_admin_dsn, "UPDATE conversations SET updated_at = now() - interval '3 days'")
        assert await purge.apply_retention(engine) == 1
    assert sql(db_admin_dsn, "SELECT rating, comment FROM message_feedback") == [(-1, None)]


async def test_the_answers_of_a_living_document_cannot_be_purged(shop, engine) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(Exception, match="may not be purged"):
        async with request_session(engine, tenant_id=shop["tenant"]) as db:
            await db.execute(
                text("SELECT atlas_purge_answers(app_tenant(), :d)"), {"d": shop["doc"]}
            )


async def test_a_purge_waits_for_a_running_worker(shop, engine, runtime, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    sql(
        db_admin_dsn,
        "UPDATE ingestion_jobs SET status = 'running', locked_until = now() + interval '5 minutes'",
    )
    assert (await delete(shop, purge_now=True)).status_code == 204
    assert await run(engine, runtime) == 0
    assert sql(db_admin_dsn, "SELECT count(*) FROM chunks")[0][0] > 0
    assert sql(db_admin_dsn, "SELECT count(*) FROM purge_records") == [(0,)]
    sql(db_admin_dsn, "UPDATE ingestion_jobs SET locked_until = now() - interval '1 second'")
    assert await run(engine, runtime) == 1


async def test_a_purge_that_fails_is_shown_and_tried_again(  # type: ignore[no-untyped-def]
    shop, engine, runtime, db_admin_dsn, monkeypatch
) -> None:
    async def broken(key: str) -> None:
        raise OSError("storage is down")

    monkeypatch.setattr(runtime.store, "delete", broken)
    assert (await delete(shop, purge_now=True)).status_code == 204
    assert await run(engine, runtime) == 1
    (record,) = (await deletions(shop))["records"]
    assert record["checked"] is False and record["problem"] == "stopped by OSError"
    assert sql(db_admin_dsn, "SELECT count(*) FROM document_versions") == [(1,)]  # rolled back
    assert await run(engine, runtime) == 0  # not at once

    monkeypatch.undo()
    sql(db_admin_dsn, "UPDATE purge_records SET next_try_at = now()")
    assert await run(engine, runtime) == 1
    (record,) = (await deletions(shop))["records"]
    assert record["checked"] is True and record["attempts"] == 2


async def test_a_restored_backup_is_purged_again(
    shop, engine, runtime, db_admin_dsn, tmp_path
) -> None:  # type: ignore[no-untyped-def]
    ledger = tmp_path / "ledger" / "purged.jsonl"
    assert (await delete(shop, purge_now=True)).status_code == 204
    assert await run(engine, runtime, str(ledger)) == 1
    (line,) = ledger.read_text("utf-8").splitlines()
    assert json.loads(line)["document_id"] == shop["doc"]
    assert "secret-leave" not in line

    # As a restore from before the deletion would leave it.
    sql(db_admin_dsn, "UPDATE documents SET status = 'active', deleted_at = NULL, purged_at = NULL")
    sql(db_admin_dsn, "DELETE FROM purge_records")
    assert await purge_replay.replay(engine, [line, line]) == (1, [])
    assert await run(engine, runtime) == 1
    assert sql(db_admin_dsn, "SELECT status, title FROM documents") == [
        ("deleted", "Deleted document")
    ]

    # Only the file store restored: the database already counts the document as purged.
    runtime.store.objects[f"{shop['tenant']}/{shop['doc']}/back/original"] = b"old text"
    assert await purge_replay.replay(engine, [line]) == (1, [])
    assert await run(engine, runtime) == 1
    assert runtime.store.objects == {}


@pytest.mark.parametrize("by", ["document", "workspace"])
async def test_a_replay_leaves_a_held_document_as_it_is(shop, engine, db_admin_dsn, by) -> None:  # type: ignore[no-untyped-def]
    line = json.dumps({"tenant_id": str(shop["tenant"]), "document_id": shop["doc"]})
    if by == "document":
        assert (await hold(shop)).status_code == 204
    else:
        await settings(shop, held=True)
    assert await purge_replay.replay(engine, [line]) == (0, [shop["doc"]])
    assert sql(db_admin_dsn, "SELECT status, deleted_at FROM documents") == [("active", None)]


async def test_a_cut_off_ledger_line_does_not_stop_a_replay(shop, engine, tmp_path) -> None:  # type: ignore[no-untyped-def]
    ledger = tmp_path / "purged.jsonl"
    ledger.write_text('{"tenant_id": "0b', "utf-8")  # a write that ran out of disk
    good = json.dumps({"tenant_id": str(shop["tenant"]), "document_id": shop["doc"]})
    purge._append(str(ledger), good)
    lines = ledger.read_text("utf-8").splitlines()
    assert purge_replay.entries(lines)[1] == 1
    assert await purge_replay.replay(engine, lines) == (1, [])


async def test_a_workspace_hold_still_lets_new_documents_in(shop) -> None:  # type: ignore[no-untyped-def]
    t = shop["tenant"]
    await settings(shop, held=True)
    new = await upload(shop["kim"], t, name="new.md", data=b"# New\n\nPage.\n", title="New")
    assert new.status_code == 202, new.text
    path = f"/documents/{shop['doc']}/versions"
    r = await shop["kim"].call("POST", path, t, files={"file": ("v2.md", b"# V2\n\nText.\n")})
    assert r.status_code == 409 and r.json()["code"] == "on_hold"


async def test_a_queued_file_waits_while_a_workspace_hold_keeps_what_it_replaces(  # type: ignore[no-untyped-def]
    shop, engine, runtime, db_admin_dsn
) -> None:
    t = shop["tenant"]
    path = f"/documents/{shop['doc']}/versions"
    v2 = await shop["kim"].call(
        "POST", path, t, files={"file": ("v2.md", b"# V2\n\nForty days of leave.\n")}
    )
    assert v2.status_code == 202, v2.text
    passages = "SELECT id FROM chunks ORDER BY id"
    before = sql(db_admin_dsn, passages)
    await settings(shop, held=True)
    for _ in range(4):  # more often than a failing job is tried
        assert await ingest(engine, runtime, t, v2.json()) == "waiting"
    assert sql(db_admin_dsn, passages) == before
    row = sql(db_admin_dsn, "SELECT status, attempt_count FROM ingestion_jobs ORDER BY created_at")
    assert row[-1] == ("queued", 0)
    await settings(shop, held=False)
    assert await ingest(engine, runtime, t, v2.json()) == "succeeded"
    assert sql(db_admin_dsn, passages) != before


async def test_a_first_file_that_is_retried_is_not_stopped_by_a_workspace_hold(  # type: ignore[no-untyped-def]
    shop, engine, runtime, monkeypatch
) -> None:
    t = shop["tenant"]
    await settings(shop, held=True)
    new = await upload(shop["kim"], t, name="n.md", data=b"# N\n\nPage.\n", title="N")

    async def down(*a: object) -> None:
        raise OSError("search is down")

    monkeypatch.setattr(runtime.index, "upsert", down)  # after the passages were saved
    assert await ingest(engine, runtime, t, new.json()) == "retry"
    monkeypatch.undo()
    assert await ingest(engine, runtime, t, new.json()) == "succeeded"


async def test_a_document_hold_can_be_placed_while_its_file_waits(  # type: ignore[no-untyped-def]
    shop, engine, runtime, db_admin_dsn
) -> None:
    t = shop["tenant"]
    path = f"/documents/{shop['doc']}/versions"
    v2 = await shop["kim"].call("POST", path, t, files={"file": ("v2.md", b"# V2\n\nNew.\n")})
    await settings(shop, held=True)
    assert await ingest(engine, runtime, t, v2.json()) == "waiting"
    before = sql(db_admin_dsn, "SELECT id FROM chunks ORDER BY id")
    assert (await hold(shop)).status_code == 204
    await settings(shop, held=False)  # the document's own hold still keeps its passages
    assert await ingest(engine, runtime, t, v2.json()) == "waiting"
    assert sql(db_admin_dsn, "SELECT id FROM chunks ORDER BY id") == before


async def test_placing_a_workspace_hold_waits_for_a_purge_in_progress(shop, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    key = "hashtextextended('atlas-hold:' || %s::text, 0)"
    with psycopg.connect(db_admin_dsn) as busy:  # as a purge holds it while it deletes files
        busy.execute(f"SELECT pg_advisory_xact_lock_shared({key})", (str(shop["tenant"]),))
        placing = asyncio.create_task(settings(shop, held=True))
        await asyncio.sleep(0.5)
        assert not placing.done()
        busy.commit()
        assert (await asyncio.wait_for(placing, 10))["held"] is True


async def test_the_removal_note_is_what_the_reader_sees(shop, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    t = shop["tenant"]
    answer = (await ask(shop["emma"], t)).json()
    assert (await delete(shop, purge_now=True)).status_code == 204
    assert await run(engine, runtime) == 1
    path = f"/conversations/{answer['conversation_id']}"
    messages = (await shop["emma"].call("GET", path, t)).json()["messages"]
    assert messages[-1]["content"] == "[Removed: a document behind this answer was deleted.]"
    assert messages[-1]["sources"] == []


async def test_a_web_address_is_logged_by_host_only() -> None:
    from atlas.api.v1.ingest import _where

    assert _where("https://files.example.com/pay/bob-salary.pdf?token=x") == "files.example.com"


async def test_the_settings_have_limits(shop) -> None:  # type: ignore[no-untyped-def]
    t = shop["tenant"]
    base = {"answers_per_user_hour": 100, "answers_per_tenant_day": 1000}
    for bad in ({"purge_after_days": 0}, {"retention_days": -1}, {"retention_days": 4000}):
        r = await shop["alice"].call("PUT", "/admin/settings", t, json={**base, **bad})
        assert r.status_code == 422, bad
    out = await settings(shop)
    assert (out["purge_after_days"], out["retention_days"], out["held"]) == (7, 0, False)


async def test_a_new_upload_is_not_held_by_another_documents_hold(shop) -> None:  # type: ignore[no-untyped-def]
    assert (await hold(shop)).status_code == 204
    r = await upload(shop["kim"], shop["tenant"], name="c.md", data=b"# C\n\nThree.\n", title="C")
    assert r.status_code == 202, r.text
