"""A synced folder. Most of these try to make it give access it shouldn't, or delete what it
shouldn't."""

# ruff: noqa: F811

import json
import os
from pathlib import Path

import pytest

from atlas.config import ConnectorConfig, get_settings
from atlas.connectors import folder, sync
from atlas.connectors.base import SourceUnavailable
from atlas.ingestion.pipeline import process_job, relay_outbox
from test_api_keys_mcp import allow, make_key, rpc
from test_ingestion_api import org, search  # noqa: F401  (org is a fixture)
from test_limits_scan_sealed import settings, sql

EMMA, KIM = "emma@example.test", "kim@example.test"


class Source:
    kind = "folder"

    def __init__(self, root: Path, engine, runtime, org, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
        self.root, self.engine, self.runtime, self.org = root, engine, runtime, org
        self.dsn = db_admin_dsn
        (root / folder.MARKER).write_text("")
        self.permissions({"readers": [EMMA]})

    def write(self, name: str, body: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {Path(name).stem}\n\n{body}\n", encoding="utf-8")

    def permissions(self, value: object) -> None:
        (self.root / folder.PERMISSIONS).write_text(json.dumps(value), encoding="utf-8")

    async def sync(self, configured: bool = True, process: bool = True, **overrides: object) -> str:
        one = ConnectorConfig(
            name="shared", kind=self.kind, path=str(self.root), workspace=self.org["tenant"]
        )
        config = get_settings().model_copy(
            update={
                "connectors": [one] if configured else [],
                "connector_interval_seconds": 0,
                **overrides,
            }
        )
        await sync.run_due(self.engine, self.runtime, config)
        if process:
            await self.work()
        await relay_outbox(self.engine, self.runtime)
        return str(sql(self.dsn, "SELECT status FROM connector_sources")[0][0])

    async def work(self) -> None:
        for tenant, job in self.runtime.dispatched:
            await process_job(self.engine, self.runtime, tenant, job)
        self.runtime.dispatched.clear()
        await relay_outbox(self.engine, self.runtime)

    async def shown(self) -> dict:  # type: ignore[type-arg]
        resp = await self.org["alice"].call("GET", "/admin/connectors", self.org["tenant"])
        (one,) = resp.json()["sources"]
        return dict(one)

    async def confirm(self, who: str, source: dict) -> int:  # type: ignore[type-arg]
        path = f"/admin/connectors/{source['id']}/confirm-removals"
        body = {"digest": source["pending_digest"]}
        return (await self.org[who].call("POST", path, self.org["tenant"], json=body)).status_code

    async def seen(self, who: str) -> set[str]:
        """The titles this person finds by searching and can also open."""
        hits = await search(self.org[who], self.org["tenant"], "policy words number")
        listed = (await self.org[who].call("GET", "/documents", self.org["tenant"])).json()
        opened = {d["title"] for d in listed["items"]}
        found = {h["document_title"] for h in hits}
        assert found <= opened
        return found

    def documents(self) -> dict[str, str]:
        rows = sql(self.dsn, "SELECT title, id FROM documents WHERE status = 'active'")
        return {title: str(i) for title, i in rows}


@pytest.fixture
def source(tmp_path, engine, runtime, org, db_admin_dsn):  # type: ignore[no-untyped-def]
    return Source(tmp_path, engine, runtime, org, db_admin_dsn)


def six(source) -> None:  # type: ignore[no-untyped-def]
    for i in range(6):
        source.write(f"f{i}.md", f"Policy words number {i}.")


async def test_each_file_is_read_by_exactly_who_is_listed(source) -> None:  # type: ignore[no-untyped-def]
    source.write("leave.md", "Policy words number one.")
    source.write("pay/salaries.md", "Policy words number two.")
    source.write("pay/open.md", "Policy words number three.")
    source.permissions(
        {
            "readers": [EMMA],
            "paths": {"pay/": [KIM], "pay/open.md": [EMMA.upper(), KIM]},
        }
    )
    assert await source.sync() == "ok"
    assert await source.seen("emma") == {"leave.md", "pay/open.md"}
    assert await source.seen("kim") == {"pay/salaries.md", "pay/open.md"}
    # The admin it is filed under reads nothing: owning a synced document gives no access.
    assert await source.seen("alice") == set()
    t, alice = source.org["tenant"], source.org["alice"]
    salaries = source.documents()["pay/salaries.md"]
    assert (await alice.call("GET", f"/documents/{salaries}/text", t)).status_code == 404
    who = (await alice.call("GET", f"/documents/{salaries}/effective-access", t)).json()
    assert [(r["email"], r["via"]) for r in who] == [(KIM, ["direct"])]


async def test_unknown_unverified_and_ambiguous_addresses_get_nothing(  # type: ignore[no-untyped-def]
    source, actor
) -> None:
    source.write("a.md", "Policy words number one.")
    source.permissions({"readers": ["nobody@example.test", "*", "everyone"]})
    await source.sync()
    assert sql(source.dsn, "SELECT count(*) FROM document_acl") == [(0,)]

    source.permissions({"readers": [EMMA]})
    await source.sync()
    assert await source.seen("emma") == {"a.md"}
    # The provider now says the address isn't verified.
    await actor("emma", verified=False).call("GET", "/me")
    await source.sync()
    assert await source.seen("kim") == set()
    assert sql(source.dsn, "SELECT count(*) FROM document_acl") == [(0,)]

    await actor("emma").call("GET", "/me")  # a newer token; the older one can't undo it
    sql(source.dsn, "UPDATE users SET verified_email = %s WHERE email = %s", EMMA, KIM)
    await source.sync()
    assert sql(source.dsn, "SELECT count(*) FROM document_acl") == [(0,)]


async def test_changes_and_removals_follow_the_source(source) -> None:  # type: ignore[no-untyped-def]
    six(source)
    assert await source.sync() == "ok"
    first = source.documents()
    await source.sync()  # nothing changed, so nothing is done
    assert sql(source.dsn, "SELECT count(*) FROM document_versions") == [(6,)]

    source.write("f0.md", "Policy words number rewritten and longer.")
    (source.root / "f5.md").unlink()
    assert await source.sync() == "ok"
    assert set(source.documents()) == set(first) - {"f5.md"}
    assert source.documents()["f0.md"] == first["f0.md"]
    assert sql(
        source.dsn, "SELECT count(*) FROM document_versions WHERE document_id = %s", first["f0.md"]
    ) == [(2,)]

    # Back to what it said before: a document can't hold the same content twice.
    source.write("f0.md", "Policy words number 0.")
    await source.sync()
    assert source.documents()["f0.md"] != first["f0.md"]
    assert "f0.md" in await source.seen("emma")


async def test_many_files_gone_at_once_waits_for_an_admin(source) -> None:  # type: ignore[no-untyped-def]
    six(source)
    await source.sync()
    for name in ("f0.md", "f1.md", "f2.md"):
        (source.root / name).unlink()
    assert await source.sync() == "paused"
    assert len(source.documents()) == 6  # nothing deleted
    assert await source.seen("emma") == {"f3.md", "f4.md", "f5.md"}  # but the gone are hidden

    one = await source.shown()
    assert one["pending_removals"] == 3
    assert await source.confirm("kim", one) == 403
    # One more goes before the next run: what was confirmed no longer covers it.
    assert await source.confirm("alice", one) == 202
    (source.root / "f3.md").unlink()
    assert await source.sync() == "paused"
    assert len(source.documents()) == 6
    assert await source.confirm("alice", one) == 409  # the old page can't confirm the new list
    # As many gone as were confirmed, but not the same ones.
    now = await source.shown()
    assert await source.confirm("alice", now) == 202
    source.write("f3.md", "Policy words number 3 again.")
    (source.root / "f4.md").unlink()
    assert await source.sync() == "paused"
    assert len(source.documents()) == 6
    assert await source.confirm("alice", await source.shown()) == 202
    assert await source.sync() == "ok"
    assert set(source.documents()) == {"f3.md", "f5.md"}


@pytest.mark.parametrize(
    "fault", ["marker", "json", "key", "twice", "slashes", "no_permissions", "missing"]
)
async def test_a_source_that_cant_be_read_changes_nothing(source, fault) -> None:  # type: ignore[no-untyped-def]
    six(source)
    await source.sync()
    before = (source.documents(), await source.seen("emma"))
    if fault == "marker":  # an empty mount looks like this
        (source.root / folder.MARKER).unlink()
    elif fault == "json":
        (source.root / folder.PERMISSIONS).write_text("{not json")
    elif fault == "key":  # "path" for "paths" would widen the restricted folder
        source.permissions({"readers": [EMMA], "path": {"f0.md": []}})
    elif fault == "twice":  # the second would silently replace the first
        (source.root / folder.PERMISSIONS).write_text(
            '{"readers": [], "paths": {"f0.md": []}, "paths": {}}'
        )
    elif fault == "slashes":
        source.permissions({"readers": [EMMA], "paths": {"./pay/": []}})
    elif fault == "no_permissions":
        (source.root / folder.PERMISSIONS).unlink()
    else:
        source.root = source.root / "not-there"
    assert await source.sync() == "error"
    assert (source.documents(), await source.seen("emma")) == before


async def test_a_hold_stops_removal_and_replacing_but_not_taking_access(source) -> None:  # type: ignore[no-untyped-def]
    six(source)
    await source.sync()
    await settings(source.org, held=True)
    (source.root / "f0.md").unlink()
    source.write("f1.md", "Policy words number changed under a hold.")
    source.permissions({"readers": [KIM]})
    assert await source.sync() == "ok"
    assert len(source.documents()) == 6
    assert sql(source.dsn, "SELECT count(*) FROM document_versions") == [(6,)]
    # f0 is gone and f1 has changed, so neither old file gains a reader.
    assert await source.seen("emma") == set()
    assert await source.seen("kim") == {"f2.md", "f3.md", "f4.md", "f5.md"}
    await settings(source.org, held=False)
    await source.sync()
    assert "f0.md" not in source.documents()
    assert sql(
        source.dsn,
        "SELECT count(*) FROM document_versions WHERE document_id = %s",
        source.documents()["f1.md"],
    ) == [(2,)]


async def test_sharing_owner_and_versions_belong_to_the_source(source) -> None:  # type: ignore[no-untyped-def]
    source.write("a.md", "Policy words number one.")
    await source.sync()
    t, alice, kim = source.org["tenant"], source.org["alice"], source.org["kim"]
    doc = source.documents()["a.md"]
    grant = {"principal_type": "workspace", "permission": "read"}
    r = await alice.call("PUT", f"/documents/{doc}/acl", t, json={"grants": [grant]})
    assert r.status_code == 409 and r.json()["code"] == "synced_document"
    r = await alice.call(
        "POST", f"/documents/{doc}/owner", t, json={"user_id": await kim.user_id()}
    )
    assert r.status_code == 409 and r.json()["code"] == "synced_document"
    for who in (alice, kim, source.org["emma"]):
        r = await who.call("POST", f"/documents/{doc}/versions", t, files={"file": ("a.md", b"x")})
        assert r.status_code in (403, 404, 409), r.text
    assert sql(source.dsn, "SELECT count(*) FROM document_versions") == [(1,)]

    # An admin can still take it out, and it stays out.
    assert (await alice.call("DELETE", f"/documents/{doc}", t)).status_code == 204
    source.write("a.md", "Policy words number one, edited at the source.")
    await source.sync()
    assert source.documents() == {}


async def test_a_source_taken_out_of_the_configuration_is_closed(source) -> None:  # type: ignore[no-untyped-def]
    source.write("a.md", "Policy words number one.")
    await source.sync()
    assert await source.sync(configured=False) == "off"
    assert await source.seen("emma") == set()
    assert await source.sync() == "ok"
    assert await source.seen("emma") == {"a.md"}


async def test_files_it_cant_take_are_reported_and_the_rest_go_in(source) -> None:  # type: ignore[no-untyped-def]
    source.write("good.md", "Policy words number one.")
    (source.root / "tool.exe").write_bytes(b"MZ\x00\x01\x02")
    (source.root / ".hidden.md").write_text("Policy words number two.")
    await source.sync()
    assert set(source.documents()) == {"good.md"}
    t = source.org["tenant"]
    (one,) = (await source.org["alice"].call("GET", "/admin/connectors", t)).json()["sources"]
    assert [p["item"] for p in one["problems"]] == ["tool.exe"] and one["documents"] == 1


async def test_new_readers_wait_for_the_new_file(source) -> None:  # type: ignore[no-untyped-def]
    """The change that opens a file to more people is often the one that took something out."""
    source.permissions({"readers": [KIM]})
    source.write("pay.md", "Policy words number one, with every salary.")
    await source.sync()
    source.write("pay.md", "Policy words number one, redacted.")
    source.permissions({"readers": [KIM, EMMA]})
    await source.sync(process=False)
    assert await source.seen("emma") == set()  # the old file is still the one served
    await source.sync(process=False)
    assert await source.seen("emma") == set()
    await source.work()
    await source.sync()
    assert await source.seen("emma") == {"pay.md"}
    hits = await search(source.org["emma"], source.org["tenant"], "policy words number")
    assert "redacted" in hits[0]["text"] and "salary" not in hits[0]["text"]


async def test_an_older_file_cant_be_published_to_new_readers(source) -> None:  # type: ignore[no-untyped-def]
    source.permissions({"readers": [KIM]})
    source.write("pay.md", "Policy words number one, with every salary.")
    await source.sync(process=False)  # nothing is served yet
    source.write("pay.md", "Policy words number one, redacted.")
    source.permissions({"readers": [KIM, EMMA]})
    await source.sync(process=False)
    first, second = list(source.runtime.dispatched)
    source.runtime.dispatched[:] = [first]  # the older job finishes first
    await source.work()
    assert await source.seen("emma") == set()
    source.runtime.dispatched[:] = [second]
    await source.work()
    await source.sync()
    assert await source.seen("emma") == {"pay.md"}


async def test_removing_a_reader_does_not_wait_for_the_import(source, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    source.permissions({"readers": [EMMA, KIM]})
    source.write("a.md", "Policy words number one.")
    await source.sync()
    source.write("a.md", "Policy words number two, longer than before.")
    source.permissions({"readers": [KIM]})

    async def down(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the object store is down")

    monkeypatch.setattr(source.runtime.store, "put", down)
    await source.sync()
    assert await source.seen("emma") == set()
    assert await source.seen("kim") == {"a.md"}


@pytest.mark.parametrize("entry", ["pay", "Pay/", "old.md", "pay/salaries.md/"])
async def test_an_entry_that_matches_nothing_widens_nothing(source, entry) -> None:  # type: ignore[no-untyped-def]
    source.write("open.md", "Policy words number one.")
    source.write("gone.md", "Policy words number two.")
    for i in range(4):
        source.write(f"other{i}.md", f"Policy words number {i + 3}.")
    await source.sync()
    source.write("pay/salaries.md", "Policy words number secret.")
    source.write("open.md", "Policy words number one, edited.")
    (source.root / "gone.md").unlink()
    source.permissions({"readers": [EMMA, KIM], "paths": {entry: [KIM]}})
    assert await source.sync() == "error"
    # Nothing new came in, nobody gained anything, and what left the source is gone.
    assert "pay/salaries.md" not in source.documents() and "gone.md" not in source.documents()
    assert await source.seen("kim") == set()
    assert "open.md" in await source.seen("emma")
    assert sql(source.dsn, "SELECT count(*) FROM document_versions") == [(6,)]
    source.permissions({"readers": [EMMA], "paths": {"pay/": [KIM]}})
    assert await source.sync() == "ok"
    assert await source.seen("kim") == {"pay/salaries.md"}


async def test_permissions_changed_mid_run_are_not_applied_to_new_text(source, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    source.write("a.md", "Policy words number one.")
    await source.sync()
    source.write("a.md", "Policy words number one and more.")
    listed = sync._list

    def restricted_then_written(config, settings):  # type: ignore[no-untyped-def]
        found = listed(config, settings)
        source.permissions({"readers": []})
        source.write("a.md", "Policy words number one, now confidential.")
        return found

    monkeypatch.setattr(sync, "_list", restricted_then_written)
    await source.sync()
    assert sql(source.dsn, "SELECT count(*) FROM document_versions") == [(1,)]
    monkeypatch.setattr(sync, "_list", listed)
    await source.sync()
    assert await source.seen("emma") == set()


async def test_a_file_that_failed_processing_is_shown_and_can_be_tried_again(source) -> None:  # type: ignore[no-untyped-def]
    source.write("a.md", "Policy words number one.")
    await source.sync(process=False)
    source.runtime.dispatched.clear()
    sql(source.dsn, "UPDATE ingestion_jobs SET status = 'failed', error_message = 'No luck.'")
    sql(source.dsn, "UPDATE document_versions SET status = 'failed'")
    one = await source.shown()
    assert one["problems"] == [{"item": "a.md", "problem": "No luck."}]
    r = await source.org["alice"].call(
        "POST", f"/admin/connectors/{one['id']}/sync", source.org["tenant"]
    )
    assert r.status_code == 202
    await source.sync()
    assert (await source.shown())["problems"] == []
    assert await source.seen("emma") == {"a.md"}


async def test_a_key_stops_when_the_address_was_not_verified_lately(  # type: ignore[no-untyped-def]
    source, client
) -> None:
    await allow(source.org)
    source.write("a.md", "Policy words number one.")
    await source.sync()
    key = (await make_key(source.org, who="emma"))["key"]
    other = (await make_key(source.org, who="kim"))["key"]
    sql(source.dsn, "UPDATE users SET verified_email_at = now() - interval '25 hours'")
    assert (await rpc(client, key, "tools/list")).status_code == 401
    assert (await rpc(client, other, "tools/list")).status_code == 200  # reads nothing synced


async def test_new_text_never_reaches_a_removed_reader(source, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    source.permissions({"readers": [EMMA, KIM]})
    source.write("pay.md", "Policy words number one.")
    await source.sync()
    source.write("pay.md", "Policy words number one, with every salary.")
    source.permissions({"readers": [KIM]})

    async def broken(*args: object) -> None:
        raise RuntimeError("the database hiccuped")

    monkeypatch.setattr(sync, "_narrow", broken)
    await source.sync()
    assert await source.seen("emma") == set()
    assert await source.seen("kim") == {"pay.md"}


async def test_a_source_that_came_back_can_be_closed_again(source, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    source.write("a.md", "Policy words number one.")
    await source.sync()
    await source.sync(configured=False)
    finish = sync._finish

    async def killed(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the process was stopped")

    monkeypatch.setattr(sync, "_finish", killed)
    await source.sync()
    assert await source.seen("emma") == {"a.md"}
    monkeypatch.setattr(sync, "_finish", finish)
    assert await source.sync(configured=False) == "off"
    assert await source.seen("emma") == set()


async def test_someone_new_to_a_file_cannot_read_what_was_saved_from_the_old_one(  # type: ignore[no-untyped-def]
    source,
) -> None:
    source.permissions({"readers": [KIM]})
    source.write("pay.md", "Policy words number one, with every salary.")
    source.write("other.md", "Policy words number two.")
    await source.sync()
    for title, content in (("pay.md", "The salaries are."), ("other.md", "Two.")):
        sql(
            source.dsn,
            "WITH a AS (INSERT INTO certified_answers (tenant_id, content, review_by)"
            " VALUES (%s, %s, current_date + 30) RETURNING tenant_id, id)"
            " INSERT INTO certified_sources (tenant_id, certified_id, rank, document_id,"
            " version_id) SELECT a.tenant_id, a.id, 1, d.id, d.current_version_id"
            " FROM a, documents d WHERE d.title = %s RETURNING 1",
            str(source.org["tenant"]),
            content,
            title,
        )
    source.write("pay.md", "Policy words number one, redacted.")
    source.permissions({"readers": [KIM, EMMA]})
    await source.sync()
    await source.sync()
    assert await source.seen("emma") == {"pay.md", "other.md"}
    # Nothing was saved from an old version of other.md, so its answer stays.
    assert sql(source.dsn, "SELECT content FROM certified_answers") == [("Two.",)]


async def test_check_now_tries_a_refused_file_again(source) -> None:  # type: ignore[no-untyped-def]
    source.write("long.md", "Policy words number one. " * 20)
    await source.sync(max_upload_bytes=100)
    assert source.documents() == {}
    await source.sync()
    assert source.documents() == {}  # nothing changed, so it isn't tried on its own
    sql(source.dsn, "UPDATE connector_sources SET run_requested = true RETURNING 1")
    await source.sync()
    assert set(source.documents()) == {"long.md"}


def test_links_are_not_followed(tmp_path) -> None:  # type: ignore[no-untyped-def]
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.md").write_text("secret")
    (root / folder.MARKER).write_text("")
    (root / folder.PERMISSIONS).write_text('{"readers": []}')
    try:
        os.symlink(outside / "secret.md", root / "file.md")
        os.symlink(outside, root / "dir", target_is_directory=True)
    except OSError:
        pytest.skip("this account can't make symbolic links")
    found = folder.listing(root, 1000)
    assert found.items == [] and "2 symbolic links" in found.notes[0]
    with pytest.raises(SourceUnavailable):
        folder.listing(root / "dir", 1000)


def test_two_sources_cant_share_a_name_in_a_workspace() -> None:
    from atlas.config import Settings

    one = {"name": "a", "path": "/x", "workspace": "00000000-0000-0000-0000-000000000001"}
    with pytest.raises(ValueError, match="same name"):
        Settings(_env_file=None, connectors=[one, one])


def test_one_source_cant_be_inside_another() -> None:
    from atlas.config import Settings

    ws = "00000000-0000-0000-0000-000000000001"
    outer = {"name": "a", "path": "/sources", "workspace": ws}
    inner = {"name": "b", "path": "/sources/hr/", "workspace": ws}
    with pytest.raises(ValueError, match="inside another"):
        Settings(_env_file=None, connectors=[outer, inner])
    Settings(_env_file=None, connectors=[outer | {"path": "/sources/hr-2"}, inner])
