"""Certified answers: permissions first, then everything that should stop one being served."""

# ruff: noqa: F811

from datetime import UTC, date, datetime, timedelta

import pytest

from atlas import purge
from atlas.ingestion.pipeline import relay_outbox
from atlas.rag import service
from helpers import add_member, make_workspace
from test_answers import doc_ready, org, parse_sse  # noqa: F401  (org is a fixture)
from test_ingestion_api import ingest
from test_scope import collection

INDIA = b"# Leave\n\nStaff in India receive 24 days of annual leave.\n"
QUESTION = "How many days of annual leave do staff in India get?"
ANSWER = "Staff in India get 24 days of annual leave. [1]"


def today() -> date:
    return datetime.now(UTC).date()  # the database compares dates in UTC


def later(days=90):  # type: ignore[no-untyped-def]
    return (today() + timedelta(days=days)).isoformat()


@pytest.fixture
async def leave(engine, runtime, org):  # type: ignore[no-untyped-def]
    """One policy that kim owns and emma can read."""
    doc = await doc_ready(
        engine, runtime, org, data=INDIA, title="India leave", share_with=org["emma"]
    )
    org["doc"] = doc["document_id"]
    return org


async def ask(o, who="kim", question=QUESTION, **extra):  # type: ignore[no-untyped-def]
    r = await o[who].call("POST", "/answers", o["tenant"], json={"question": question, **extra})
    assert r.status_code == 200, r.text
    return r.json()


async def certify(o, message_id=None, who="kim", **over):  # type: ignore[no-untyped-def]
    if message_id is None:
        message_id = (await ask(o, "kim"))["message_id"]
    body = {
        "message_id": message_id,
        "questions": [QUESTION],
        "content": ANSWER,
        "review_by": later(),
        **over,
    }
    return await o[who].call("POST", "/certified-answers", o["tenant"], json=body)


async def certified(o, **over):  # type: ignore[no-untyped-def]
    r = await certify(o, **over)
    assert r.status_code == 201, r.text
    return r.json()


async def test_the_same_words_get_the_certified_answer_without_a_model(leave, runtime) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    assert made["needs_review"] == [] and made["by"] == "kim@example.test"
    calls = len(runtime.llm.calls)
    got = await ask(leave, "emma", "  how many DAYS of annual leave do staff in India get  ")
    assert got["text"] == ANSWER and got["certified"]["by"] == "kim@example.test"
    assert got["model"] == "none" and got["citations"] == [1]
    assert got["sources"][0]["title"] == "India leave" and "24 days" in got["sources"][0]["text"]
    assert len(runtime.llm.calls) == calls
    saved = await leave["emma"].call(
        "GET", f"/conversations/{got['conversation_id']}", leave["tenant"]
    )
    assert saved.json()["messages"][1]["certified"]["current"] is True
    usage = await leave["alice"].call("GET", "/admin/usage", leave["tenant"])
    assert "certified" in [k["kind"] for k in usage.json()["by_kind"]]


async def test_the_stream_serves_it_too(leave) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    r = await leave["emma"].call(
        "POST", "/answers/stream", leave["tenant"], json={"question": QUESTION}
    )
    events = dict(parse_sse(r.text))
    assert events["done"]["certified"]["by"] == "kim@example.test"
    assert events["done"]["text"] == ANSWER and events["sources"]["sources"][0]["n"] == 1


async def test_different_words_go_to_the_model(leave) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    got = await ask(leave, "emma", "How many days of annual leave do staff get?")
    assert got["certified"] is None and got["model"] != "none"


async def test_someone_who_cannot_read_every_source_gets_no_sign_of_it(leave) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    t = leave["tenant"]
    r = await leave["kim"].call("PUT", f"/documents/{leave['doc']}/acl", t, json={"grants": []})
    assert r.status_code == 200
    got = await ask(leave, "emma")
    assert got["certified"] is None and ANSWER not in got["text"]
    # An admin's role alone opens nothing either.
    assert (await ask(leave, "alice"))["certified"] is None
    listed = await leave["alice"].call("GET", "/certified-answers", t)
    assert listed.json() == []


async def test_a_served_answer_is_hidden_after_a_revoke(leave, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    got = await ask(leave, "emma")
    t = leave["tenant"]
    await leave["kim"].call("PUT", f"/documents/{leave['doc']}/acl", t, json={"grants": []})
    saved = await leave["emma"].call("GET", f"/conversations/{got['conversation_id']}", t)
    answer = saved.json()["messages"][1]
    assert answer["withheld"] and ANSWER not in answer["content"] and answer["certified"] is None


async def test_who_may_certify(leave, actor) -> None:  # type: ignore[no-untyped-def]
    mine = await ask(leave, "emma")
    assert (await certify(leave, mine["message_id"], "emma")).status_code == 403
    audrey = actor("audrey")
    await add_member(leave["alice"], leave["tenant"], audrey, "audrey@example.test", "auditor")
    assert (await audrey.call("GET", "/certified-answers", leave["tenant"])).status_code == 403
    # Another person's answer is not theirs to certify, or even to find.
    assert (await certify(leave, mine["message_id"], "kim")).status_code == 404


async def test_only_a_first_cited_answer_and_only_its_own_sources(leave) -> None:  # type: ignore[no-untyped-def]
    first = await ask(leave)
    follow = await ask(
        leave, question="And annual leave?", conversation_id=first["conversation_id"]
    )
    assert (await certify(leave, follow["message_id"])).json()["code"] == "not_certifiable"
    for content in ("No citation at all.", "Two sources [1] [2]", "NO_ANSWER"):
        r = await certify(leave, first["message_id"], content=content)
        assert r.status_code == 422 and r.json()["code"] == "bad_citations", content
    for review_by in (today().isoformat(), later(400)):
        r = await certify(leave, first["message_id"], review_by=review_by)
        assert r.json()["code"] == "bad_review_date", review_by


async def test_certifying_is_refused_after_the_file_changed(leave, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    first = await ask(leave)
    await new_version(leave, engine, runtime, b"# Leave\n\nStaff in India receive 26 days.\n")
    r = await certify(leave, first["message_id"])
    assert r.status_code == 409 and r.json()["code"] == "sources_changed"


async def new_version(o, engine, runtime, data):  # type: ignore[no-untyped-def]
    r = await o["kim"].call(
        "POST",
        f"/documents/{o['doc']}/versions",
        o["tenant"],
        files={"file": ("leave.md", data, "text/markdown")},
    )
    assert r.status_code == 202, r.text
    assert await ingest(engine, runtime, o["tenant"], r.json()) == "succeeded"
    await relay_outbox(engine, runtime)


async def test_a_new_version_stops_it_being_served(leave, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    before = await ask(leave, "emma")
    await new_version(leave, engine, runtime, b"# Leave\n\nStaff in India receive 26 days.\n")
    assert (await ask(leave, "emma"))["certified"] is None
    listed = await leave["kim"].call("GET", "/certified-answers", leave["tenant"])
    assert listed.json()[0]["needs_review"] == ["changed"]
    saved = await leave["emma"].call(
        "GET", f"/conversations/{before['conversation_id']}", leave["tenant"]
    )
    assert saved.json()["messages"][1]["certified"] == {"current": False, "by": None, "at": None}


async def test_review_dates_stop_it_being_served(leave) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    past = (today() - timedelta(days=1)).isoformat()
    await leave["kim"].call(
        "PATCH", f"/documents/{leave['doc']}/freshness", leave["tenant"], json={"review_by": past}
    )
    assert (await ask(leave, "emma"))["certified"] is None
    listed = await leave["kim"].call("GET", "/certified-answers", leave["tenant"])
    assert listed.json()[0]["needs_review"] == ["overdue"]


async def test_a_replacement_counts_only_for_those_who_can_read_it(leave, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    newer = await doc_ready(engine, runtime, leave, data=INDIA, title="India leave 2027")
    t = leave["tenant"]
    r = await leave["kim"].call(
        "PATCH",
        f"/documents/{leave['doc']}/freshness",
        t,
        json={"replaced_by": newer["document_id"]},
    )
    assert r.status_code == 200, r.text
    assert (await ask(leave, "emma"))["certified"] is not None  # she can't see the newer one
    assert (await ask(leave, "kim"))["certified"] is None
    # Deleting the replacement does not make the old answer current again for kim.
    await leave["kim"].call("DELETE", f"/documents/{newer['document_id']}", t)
    assert (await ask(leave, "kim"))["certified"] is None


async def test_the_same_words_cannot_be_certified_twice(leave) -> None:  # type: ignore[no-untyped-def]
    message = (await ask(leave))["message_id"]
    await certified(leave, message_id=message)
    again = (await ask(leave, skip_certified=True))["message_id"]
    for same in (message, again):
        r = await certify(leave, message_id=same)
        assert r.status_code == 409 and r.json()["code"] == "duplicate_wording"
    assert (await ask(leave, "emma"))["certified"] is not None


async def test_certifying_again_after_a_change_replaces_the_stale_one(
    leave, engine, runtime
) -> None:  # type: ignore[no-untyped-def]
    old = await certified(leave)
    await new_version(leave, engine, runtime, b"# Leave\n\nStaff in India receive 26 days.\n")
    assert (await ask(leave, "emma"))["certified"] is None
    fresh = await certified(leave, content="Staff in India get 26 days of annual leave. [1]")
    assert fresh["needs_review"] == []
    assert (await ask(leave, "emma"))["text"].startswith("Staff in India get 26 days")
    gone = await leave["kim"].call("GET", f"/certified-answers/{old['id']}", leave["tenant"])
    assert gone.status_code == 404


async def test_two_curators_who_cannot_see_each_other_leave_neither_served(  # type: ignore[no-untyped-def]
    leave, engine, runtime, actor
) -> None:
    mine = await certified(leave)
    paul = actor("paul")
    await add_member(
        leave["alice"], leave["tenant"], paul, "paul@example.test", "knowledge_manager"
    )
    theirs = {**leave, "kim": paul}
    other = await doc_ready(
        engine, runtime, theirs, data=INDIA, title="Paul's leave", share_with=leave["emma"]
    )
    await certified(theirs, message_id=(await ask(theirs, skip_certified=True))["message_id"])
    assert (await ask(leave, "emma"))["certified"] is None
    # A curator who comes to read both is told why, and nobody learns of one they can't read.
    listed = await leave["kim"].call("GET", "/certified-answers", leave["tenant"])
    assert [a["needs_review"] for a in listed.json()] == [[]]
    grants = {
        "grants": [
            {
                "principal_type": "user",
                "principal_id": await leave["kim"].user_id(),
                "permission": "read",
            }
        ]
    }
    r = await paul.call(
        "PUT", f"/documents/{other['document_id']}/acl", leave["tenant"], json=grants
    )
    assert r.status_code < 300, r.text
    listed = await leave["kim"].call("GET", "/certified-answers", leave["tenant"])
    assert {a["id"]: a["needs_review"] for a in listed.json()}[mine["id"]] == ["duplicate"]


async def test_a_changed_main_question_is_certified_anew(leave) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    path = f"/certified-answers/{made['id']}"
    r = await leave["kim"].call(
        "PATCH", path, leave["tenant"], json={"questions": [QUESTION, "Leave in India?"]}
    )
    assert r.status_code == 200 and r.json()["id"] == made["id"]
    r = await leave["kim"].call(
        "PATCH", path, leave["tenant"], json={"questions": ["Holiday allowance in India?"]}
    )
    assert r.status_code == 200 and r.json()["id"] != made["id"]
    assert r.json()["content"] == made["content"]


async def test_withdrawn_while_being_served_is_not_served(leave, engine, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    real = service.reserve

    async def slow(db, limits, kind):  # type: ignore[no-untyped-def]
        if kind == "certified":  # someone withdraws it while this question waits its turn
            r = await leave["kim"].call(
                "DELETE", f"/certified-answers/{made['id']}", leave["tenant"]
            )
            assert r.status_code == 204
        return await real(db, limits, kind)

    monkeypatch.setattr(service, "reserve", slow)
    got = await ask(leave, "emma")
    assert got["certified"] is None and got["model"] != "none"


async def test_an_answer_certified_after_the_replacement_was_deleted_is_served(  # type: ignore[no-untyped-def]
    leave, engine, runtime
) -> None:
    before = await certified(leave)
    newer = await doc_ready(
        engine, runtime, leave, data=INDIA, title="India leave 2", share_with=leave["emma"]
    )
    path = f"/documents/{leave['doc']}/freshness"
    r = await leave["kim"].call(
        "PATCH", path, leave["tenant"], json={"replaced_by": newer["document_id"]}
    )
    assert r.status_code == 200, r.text
    r = await leave["kim"].call("DELETE", f"/documents/{newer['document_id']}", leave["tenant"])
    assert r.status_code == 204
    # What was certified before is still out of date; what is checked now is not.
    assert (await ask(leave, "emma"))["certified"] is None
    fresh = await certified(leave)
    assert fresh["needs_review"] == [] and fresh["id"] != before["id"]
    assert (await ask(leave, "emma"))["certified"] is not None


async def test_purging_the_replacement_does_not_bring_the_old_answer_back(  # type: ignore[no-untyped-def]
    leave, engine, runtime
) -> None:
    await certified(leave)
    newer = await doc_ready(
        engine, runtime, leave, data=INDIA, title="India leave 2", share_with=leave["emma"]
    )
    path = f"/documents/{leave['doc']}/freshness"
    r = await leave["kim"].call(
        "PATCH", path, leave["tenant"], json={"replaced_by": newer["document_id"]}
    )
    assert r.status_code == 200, r.text
    gone = f"/documents/{newer['document_id']}?purge=true"
    assert (await leave["kim"].call("DELETE", gone, leave["tenant"])).status_code == 204
    assert await purge.purge_due(engine, runtime, "") == 1
    assert (await ask(leave, "emma"))["certified"] is None
    listed = (await leave["kim"].call("GET", "/certified-answers", leave["tenant"])).json()
    assert listed == [] or listed.get("items") == []


async def test_not_for_follow_ups_research_or_a_scope_without_its_sources(leave) -> None:  # type: ignore[no-untyped-def]
    await certified(leave)
    start = await ask(leave, "emma", "What is the leave policy?")
    follow = await ask(leave, "emma", conversation_id=start["conversation_id"])
    assert follow["certified"] is None
    empty = await collection(leave, "Empty", [])
    assert (await ask(leave, "kim", scope={"collection_ids": [empty]}))["certified"] is None
    one = await ask(leave, "kim", scope={"document_id": leave["doc"]})
    assert one["certified"] is not None


async def test_asking_the_model_instead_hides_the_certified_text_from_it(leave, runtime) -> None:  # type: ignore[no-untyped-def]
    await certified(leave, content="Certified wording: 24 days. [1]")
    got = await ask(leave, "emma")
    again = await ask(leave, "emma", conversation_id=got["conversation_id"], skip_certified=True)
    assert again["certified"] is None
    assert not any("Certified wording" in m.content for m in runtime.llm.calls[-1])


async def test_editing_makes_a_new_one_and_withdrawing_removes_it(leave) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    t = leave["tenant"]
    before = await ask(leave, "emma")
    r = await leave["alice"].call("PATCH", f"/certified-answers/{made['id']}", t, json={})
    assert r.status_code == 404  # the admin can't read the source
    r = await leave["kim"].call(
        "PATCH", f"/certified-answers/{made['id']}", t, json={"content": "24 days. [1]"}
    )
    assert r.status_code == 200 and r.json()["id"] != made["id"], r.text
    assert (await ask(leave, "emma"))["text"] == "24 days. [1]"
    saved = await leave["emma"].call("GET", f"/conversations/{before['conversation_id']}", t)
    assert saved.json()["messages"][1]["certified"]["current"] is False
    assert (
        await leave["kim"].call("DELETE", f"/certified-answers/{r.json()['id']}", t)
    ).status_code == 204
    assert (await ask(leave, "emma"))["certified"] is None


async def test_deleting_a_source_deletes_the_certified_answer(leave) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    t = leave["tenant"]
    await leave["kim"].call("DELETE", f"/documents/{leave['doc']}", t)
    assert (
        await leave["kim"].call("GET", f"/certified-answers/{made['id']}", t)
    ).status_code == 404
    events = (await leave["alice"].call("GET", "/admin/audit-events", t)).text
    assert "certified.delete" in events and made["id"] in events


async def test_another_workspace_sees_and_gets_nothing(leave, actor) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    zoe = actor("zoe")
    other = str(await make_workspace(zoe, "Other"))
    assert (await zoe.call("GET", "/certified-answers", other)).json() == []
    assert (await zoe.call("GET", f"/certified-answers/{made['id']}", other)).status_code == 404
    r = await zoe.call("POST", "/answers", other, json={"question": QUESTION})
    assert r.status_code == 200, r.text
    assert r.json()["certified"] is None


async def test_audit_events_hold_ids_and_no_text(leave) -> None:  # type: ignore[no-untyped-def]
    made = await certified(leave)
    events = await leave["alice"].call("GET", "/admin/audit-events", leave["tenant"])
    mine = [e for e in events.json()["items"] if e["action"] == "certified.create"]
    assert mine[0]["resource_id"] == made["id"]
    assert QUESTION not in events.text and "24 days" not in events.text
