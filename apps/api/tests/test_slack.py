"""Slack as a source. The reading is tested on its own; what reaches whom, through the engine."""

# ruff: noqa: F811

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from atlas.config import ConnectorConfig
from atlas.connectors import slack, sync
from atlas.connectors.base import SourceUnavailable
from atlas.evaluation.dataset import load_dataset
from test_connectors import EMMA, KIM, Source
from test_ingestion_api import org, search  # noqa: F401  (org is a fixture)
from test_limits_scan_sealed import settings, sql

REPO = Path(__file__).resolve().parents[3]
SAMPLE = REPO / "infra" / "demo" / "sources" / "slack-export"


def ts(day: int, hour: int, minute: int = 0) -> str:
    return f"{int(datetime(2026, 11, day, hour, minute, tzinfo=UTC).timestamp())}.000100"


def message(user: str, words: str, at: str, **extra: object) -> dict:  # type: ignore[type-arg]
    return {"type": "message", "user": user, "text": words, "ts": at, **extra}


def dump(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def person(uid: str, name: str, email: str, **extra: object) -> dict:  # type: ignore[type-arg]
    return {"id": uid, "name": name, "profile": {"email": email}, **extra}


USERS = [person("U1", "kim", KIM.upper()), person("U2", "emma", EMMA)]


def export(root: Path, days: dict[str, list[dict]], members: list[str]) -> None:  # type: ignore[type-arg]
    dump(root / "users.json", USERS)
    dump(root / "channels.json", [{"id": "C1", "name": "team", "members": members}])
    for day, messages in days.items():
        dump(root / "team" / f"{day}.json", messages)


def text_of(listing, external_id: str) -> str:  # type: ignore[no-untyped-def]
    (item,) = [i for i in listing.items if i.external_id == external_id]
    return item.load().decode()


# --- reading ---


def test_the_sample_export_reads_as_expected() -> None:
    found = slack.export_listing(SAMPLE, 10_000_000)
    readers = {i.external_id: i.readers for i in found.items}
    kim, emma, finn = (f"{n}@atlas.demo" for n in ("kim", "emma", "finn"))
    # The bot and the deactivated account in #general are given nothing.
    assert readers["C01GEN/2026-11-03"] == {kim, emma, finn}
    assert readers["C02ENG/2026-11-03"] == {emma, finn}
    assert readers["G01LEAD/2026-11-04"] == {kim}
    said = text_of(found, "C02ENG/2026-11-03")
    assert "14:09 Finn, replying to Emma: Looking." in said
    assert "14:40 Emma, following up: Nice." in said
    assert "@Finn you're the floor warden" in text_of(found, "C01GEN/2026-11-04")


def test_the_evaluation_set_matches_the_connector() -> None:
    root = REPO / "evals" / "datasets" / "chat-v1"
    ds = load_dataset(root)
    made = {i.filename: i.load() for i in slack.export_listing(SAMPLE, 10_000_000).items}
    assert set(made) == set(ds.documents)
    for name, data in made.items():
        assert (root / "corpus" / name).read_bytes().replace(b"\r\n", b"\n") == data, name


def test_threads_markup_edits_and_system_messages(tmp_path) -> None:  # type: ignore[no-untyped-def]
    first = ts(1, 9)
    export(
        tmp_path,
        {
            "2026-11-01": [
                message(
                    "U1", "See <https://x.test/a|the plan> in <#C9|ops> <!here> &lt;b&gt;", first
                ),
                message("U2", "joined", ts(1, 9, 1), subtype="channel_join"),
                message("U2", "old words", ts(1, 9, 2)),
                message("U2", "gone", ts(1, 9, 3)),
                {
                    "type": "message",
                    "subtype": "message_deleted",
                    "ts": ts(1, 10),
                    "original_ts": ts(1, 9, 3),
                },
                {
                    "type": "message",
                    "subtype": "message_changed",
                    "ts": ts(1, 10, 1),
                    "original_ts": ts(1, 9, 2),
                    "message": {"text": "new words"},
                },
                message("U1", "# not a heading\nsecond line", ts(1, 11)),
            ],
            # A reply a day later stays with the message that started the thread.
            "2026-11-02": [message("U2", "late answer", ts(2, 8), thread_ts=first)],
        },
        ["U1", "U2"],
    )
    found = slack.export_listing(tmp_path, 10_000)
    assert [i.external_id for i in found.items] == ["C1/2026-11-01"]
    body = text_of(found, "C1/2026-11-01")
    assert "09:00 kim: See the plan (https://x.test/a) in #ops @here <b>" in body
    assert "2026-11-02 08:00 emma, replying to kim: late answer" in body
    assert "new words" in body and "old words" not in body
    assert "gone" not in body and "joined" not in body
    assert "11:00 kim: # not a heading second line" in body
    assert slack.messages_of(body.encode())[0].startswith("09:00 kim")


@pytest.mark.parametrize("fault", ["missing", "name", "json", "not_a_list"])
def test_an_export_that_cant_be_understood_is_refused(tmp_path, fault) -> None:  # type: ignore[no-untyped-def]
    export(tmp_path, {"2026-11-01": [message("U1", "hello", ts(1, 9))]}, ["U1"])
    if fault == "missing":
        (tmp_path / "users.json").unlink()
    elif fault == "name":  # a channel name is used as a folder name
        dump(tmp_path / "channels.json", [{"id": "C1", "name": "../../etc", "members": []}])
    elif fault == "json":
        (tmp_path / "team" / "2026-11-01.json").write_text("[{", encoding="utf-8")
    else:
        dump(tmp_path / "channels.json", {"id": "C1"})
    with pytest.raises(SourceUnavailable):
        slack.export_listing(tmp_path, 10_000)


def test_an_export_reached_through_a_link_is_refused(tmp_path) -> None:  # type: ignore[no-untyped-def]
    root, outside = tmp_path / "export", tmp_path / "outside"
    export(root, {}, ["U1"])
    dump(outside / "2026-11-01.json", [message("U1", "secret", ts(1, 9))])
    try:
        os.symlink(outside, root / "team", target_is_directory=True)
    except OSError:
        pytest.skip("this account can't make symbolic links")
    with pytest.raises(SourceUnavailable, match="symbolic link"):
        slack.export_listing(root, 10_000)


def test_direct_messages_are_never_read(tmp_path) -> None:  # type: ignore[no-untyped-def]
    export(tmp_path, {"2026-11-01": [message("U1", "in the channel", ts(1, 9))]}, ["U1"])
    dump(tmp_path / "dms.json", [{"id": "D1", "members": ["U1", "U2"]}])
    dump(tmp_path / "D1" / "2026-11-01.json", [message("U1", "private", ts(1, 9))])
    found = slack.export_listing(tmp_path, 10_000)
    assert [i.external_id for i in found.items] == ["C1/2026-11-01"]


def fake_slack(seen: list[httpx.Request], fail: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    parent = ts(1, 9)
    limited = {"left": 1}

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        method = request.url.path.rsplit("/", 1)[1]
        query = dict(request.url.params)
        if fail and method in fail:
            return httpx.Response(200, json={"ok": False, "error": fail[method]})
        if method == "users.list":
            if "cursor" not in query:
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "members": USERS[:1],
                        "response_metadata": {"next_cursor": "2"},
                    },
                )
            return httpx.Response(200, json={"ok": True, "members": USERS[1:]})
        if method == "conversations.list":
            channels = [
                {"id": "C1", "name": "team", "is_member": True},
                {"id": "C2", "name": "not-invited", "is_member": False},
            ]
            return httpx.Response(200, json={"ok": True, "channels": channels})
        assert query["channel"] == "C1", "read a channel the app isn't in"
        if method == "conversations.members":
            return httpx.Response(200, json={"ok": True, "members": ["U1"]})
        if method == "conversations.history":
            if limited["left"]:
                limited["left"] -= 1
                return httpx.Response(429, headers={"Retry-After": "3"})
            top = message("U1", "question", parent, thread_ts=parent, reply_count=1)
            return httpx.Response(200, json={"ok": True, "messages": [top]})
        replies = [
            message("U1", "question", parent, thread_ts=parent),
            message("U2", "answer", ts(1, 10), thread_ts=parent),
        ]
        return httpx.Response(200, json={"ok": True, "messages": replies})

    return httpx.MockTransport(answer)


def test_reading_a_workspace(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    waited: list[float] = []
    monkeypatch.setattr(slack.time, "sleep", waited.append)
    seen: list[httpx.Request] = []
    found = slack.live_listing("xoxb-test", 10_000, fake_slack(seen))
    (item,) = found.items
    assert item.external_id == "C1/2026-11-01" and item.readers == {KIM}
    body = item.load().decode()
    assert body.count("question") == 1 and "10:00 emma, replying to kim: answer" in body
    assert waited == [3]
    order = [r.url.path.rsplit("/", 1)[1] for r in seen]
    assert order.index("conversations.history") < order.index("conversations.members")
    assert order.index("conversations.members") < order.index("users.list")
    assert {r.url.host for r in seen} == {"slack.com"}
    assert all(r.headers["Authorization"] == "Bearer xoxb-test" for r in seen)


@pytest.mark.parametrize("method", ["users.list", "conversations.members", "conversations.replies"])
def test_a_refusal_from_slack_changes_nothing_and_keeps_the_token_out(  # type: ignore[no-untyped-def]
    monkeypatch, method
) -> None:
    monkeypatch.setattr(slack.time, "sleep", lambda s: None)
    with pytest.raises(SourceUnavailable, match="invalid_auth") as refused:
        slack.live_listing("xoxb-test", 10_000, fake_slack([], {method: "invalid_auth"}))
    assert "xoxb" not in str(refused.value)


def test_no_token_and_no_network() -> None:
    with pytest.raises(SourceUnavailable, match="ATLAS_SLACK_TOKEN"):
        slack.live_listing("", 10_000)

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(SourceUnavailable) as failed:
        slack.live_listing("xoxb-test", 10_000, httpx.MockTransport(down))
    assert "xoxb" not in str(failed.value)


def test_which_connectors_take_a_path() -> None:
    ws = "00000000-0000-0000-0000-000000000001"
    ConnectorConfig(name="chat", kind="slack", workspace=ws)
    with pytest.raises(ValueError, match="takes no path"):
        ConnectorConfig(name="chat", kind="slack", path="/x", workspace=ws)
    with pytest.raises(ValueError, match="needs a path"):
        ConnectorConfig(name="chat", kind="slack_export", workspace=ws)


def test_odd_values_are_cleaned_or_left_out(tmp_path) -> None:  # type: ignore[no-untyped-def]
    export(
        tmp_path,
        {
            "2026-11-01": [
                message("U1", "nul\x00 bell\x07 half \ud83d pair", ts(1, 9)),
                message("U1", "from the year a billion", "9" * 30),
                message("", "approved", ts(1, 9, 1), subtype="bot_message", username="kim"),
                message("U1", "sent through an app", ts(1, 9, 2), bot_id="B1"),
            ]
        },
        ["U1"],
    )
    dump(tmp_path / "channels.json", [{"id": "C1", "name": "team", "members": None}])
    body = text_of(slack.export_listing(tmp_path, 10_000), "C1/2026-11-01")
    assert "09:00 kim: nul bell half pair" in body and "billion" not in body
    assert "09:01 kim (app): approved" in body and "09:02 kim (app): sent through" in body


@pytest.mark.parametrize(
    ("file", "extra"),
    [
        ("groups.json", {"id": "G1", "name": "team"}),  # one folder, two sets of members
        ("groups.json", {"id": "G1", "name": "TEAM"}),
        ("groups.json", {"id": "C1", "name": "other"}),  # one id twice
        ("mpims.json", {"id": "M1", "name": "team"}),  # a channel claiming a private folder
        ("dms.json", {"id": "team"}),
    ],
)
def test_conversations_that_collide_are_refused(tmp_path, file, extra) -> None:  # type: ignore[no-untyped-def]
    export(tmp_path, {"2026-11-01": [message("U1", "hello", ts(1, 9))]}, ["U1"])
    dump(tmp_path / file, [extra])
    with pytest.raises(SourceUnavailable, match="share a name or id"):
        slack.export_listing(tmp_path, 10_000)


def test_a_folder_that_cant_be_read_isnt_an_empty_channel(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    export(tmp_path, {}, ["U1"])
    assert slack.export_listing(tmp_path, 10_000).items == []  # nobody wrote: no folder
    (tmp_path / "team").mkdir()

    def denied(path: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(slack.os, "scandir", denied)
    with pytest.raises(SourceUnavailable):
        slack.export_listing(tmp_path, 10_000)


# --- through the engine ---


class Chat(Source):
    kind = "slack_export"

    def days(self, days: dict[str, list[dict]], members: list[str]) -> None:  # type: ignore[type-arg]
        shutil.rmtree(self.root / "team", ignore_errors=True)
        export(self.root, days, members)

    def stored(self) -> str:
        """Every word still held for any document, deleted or not."""
        keys = sql(
            self.dsn,
            "SELECT v.storage_key FROM document_versions v JOIN documents d ON d.id = v.document_id"
            " WHERE d.purge_requested_at IS NULL",
        )
        return b"".join(self.runtime.store.objects[k] for (k,) in keys).decode()


@pytest.fixture
def chat(tmp_path, engine, runtime, org, db_admin_dsn):  # type: ignore[no-untyped-def]
    return Chat(tmp_path, engine, runtime, org, db_admin_dsn)


ONE = message("U1", "Policy words number one.", ts(1, 9))
TWO = message("U1", "Policy words number two, the salary figures.", ts(1, 10))


async def test_only_a_channels_members_read_it(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    assert await chat.sync() == "ok"
    assert await chat.seen("kim") == {"#team 2026-11-01"}
    assert await chat.seen("emma") == set() and await chat.seen("alice") == set()
    chat.days({"2026-11-01": [ONE]}, ["U1", "U2"])
    await chat.sync()
    assert await chat.seen("emma") == {"#team 2026-11-01"}
    chat.days({"2026-11-01": [ONE]}, ["U2"])
    await chat.sync()
    assert await chat.seen("kim") == set()


async def test_new_messages_add_a_version_and_taken_back_ones_are_not_kept(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    await chat.sync()
    first = chat.documents()["#team 2026-11-01"]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    assert chat.documents()["#team 2026-11-01"] == first
    assert sql(chat.dsn, "SELECT count(*) FROM document_versions") == [(2,)]

    chat.days({"2026-11-01": [ONE]}, ["U1"])  # the second message was deleted
    await chat.sync()
    assert chat.documents()["#team 2026-11-01"] != first
    assert sql(
        chat.dsn, "SELECT purge_requested_at IS NOT NULL FROM documents WHERE id = %s", first
    ) == [(True,)]
    assert "salary" not in chat.stored()
    hits = await search(chat.org["kim"], chat.org["tenant"], "salary figures")
    assert all("salary" not in h["text"] for h in hits)


async def test_an_edited_message_leaves_no_copy_behind(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    edited = TWO | {"text": "Policy words number two, reworded."}
    chat.days({"2026-11-01": [ONE, edited]}, ["U1"])
    await chat.sync()
    assert "salary" not in chat.stored() and "reworded" in chat.stored()


async def test_a_day_that_disappears_is_purged(chat) -> None:  # type: ignore[no-untyped-def]
    days = {
        f"2026-11-0{i}": [message("U1", f"Policy words number {i}.", ts(i, 9))] for i in range(1, 7)
    }
    chat.days(days, ["U1"])
    await chat.sync()
    gone = chat.documents()["#team 2026-11-06"]
    del days["2026-11-06"]
    chat.days(days, ["U1"])
    await chat.sync()
    assert "#team 2026-11-06" not in chat.documents()
    assert sql(
        chat.dsn, "SELECT purge_requested_at IS NOT NULL FROM documents WHERE id = %s", gone
    ) == [(True,)]


async def test_a_full_workspace_doesnt_keep_what_was_taken_back(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    await settings(chat.org, max_documents=1)  # the old one counts until it is purged
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    await chat.sync()
    assert chat.documents() == {} and "salary" not in chat.stored()
    assert (await chat.shown())["problems"]
    await settings(chat.org, max_documents=10)
    await chat.sync()
    assert "#team 2026-11-01" in chat.documents() and "salary" not in chat.stored()


async def test_a_refused_new_file_doesnt_keep_the_old_one(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    chat.days({"2026-11-01": [ONE, TWO | {"text": "reworded " * 100}]}, ["U1"])
    await chat.sync(max_upload_bytes=300)
    assert chat.documents() == {} and "salary" not in chat.stored()


async def test_a_renamed_channel_replaces_its_documents(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    await chat.sync()
    (chat.root / "team").rename(chat.root / "crew")
    dump(chat.root / "channels.json", [{"id": "C1", "name": "crew", "members": ["U1"]}])
    await chat.sync()
    assert list(chat.documents()) == ["#crew 2026-11-01"]
    assert "#team" not in chat.stored()


async def test_taking_back_one_of_two_equal_messages_counts(chat) -> None:  # type: ignore[no-untyped-def]
    again = TWO | {"ts": ts(1, 10) + "9"}
    chat.days({"2026-11-01": [ONE, TWO, again]}, ["U1"])
    await chat.sync()
    first = chat.documents()["#team 2026-11-01"]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    assert chat.documents()["#team 2026-11-01"] != first
    assert chat.stored().count("salary") == 1


async def test_taken_back_from_a_document_deleted_in_atlas_is_purged(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    doc = chat.documents()["#team 2026-11-01"]
    gone = await chat.org["alice"].call("DELETE", f"/documents/{doc}", chat.org["tenant"])
    assert gone.status_code == 204, gone.text
    await chat.sync()
    wanted = "SELECT purge_requested_at IS NOT NULL FROM documents WHERE id = %s"
    assert sql(chat.dsn, wanted, doc) == [(False,)]  # nothing changed at the source
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    await chat.sync()
    assert sql(chat.dsn, wanted, doc) == [(True,)]


async def test_a_legal_hold_keeps_the_text_until_it_is_lifted(chat) -> None:  # type: ignore[no-untyped-def]
    chat.days({"2026-11-01": [ONE, TWO]}, ["U1"])
    await chat.sync()
    doc = chat.documents()["#team 2026-11-01"]
    path, t, alice = f"/documents/{doc}", chat.org["tenant"], chat.org["alice"]
    held = await alice.call("PUT", f"{path}/hold", t, json={"held": True})
    assert held.status_code == 204, held.text
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    await chat.sync()
    assert "salary" in chat.stored() and (await chat.shown())["problems"]

    # Lifted, then deleted in Atlas before the next run: the file mustn't wait out retention.
    await alice.call("PUT", f"{path}/hold", t, json={"held": False})
    assert (await alice.call("DELETE", path, t)).status_code == 204
    await chat.sync()
    wanted = "SELECT purge_requested_at IS NOT NULL FROM documents WHERE id = %s"
    assert sql(chat.dsn, wanted, doc) == [(True,)]


@pytest.mark.parametrize("fault", ["twice", "odd"])
async def test_a_listing_that_cant_be_trusted_is_reported_and_changes_nothing(  # type: ignore[no-untyped-def]
    chat, monkeypatch, fault
) -> None:
    chat.days({"2026-11-01": [ONE]}, ["U1"])
    await chat.sync()
    before = chat.documents()
    real = slack.export_listing

    def broken(*args):  # type: ignore[no-untyped-def]
        if fault == "odd":
            raise AttributeError("'str' object has no attribute 'get': the secret words")
        found = real(*args)
        return type(found)(found.items * 2)

    monkeypatch.setattr(sync.slack, "export_listing", broken)
    assert await chat.sync() == "error"
    assert chat.documents() == before and await chat.seen("kim") == {"#team 2026-11-01"}
    assert "secret words" not in str(await chat.shown())
