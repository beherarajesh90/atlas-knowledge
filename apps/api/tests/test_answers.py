"""Answers, citations, abstention and conversation history, against a real database."""

import asyncio
import json
import uuid

import psycopg
import pytest
from sqlalchemy import text

from atlas.api.v1.search import Hit
from atlas.auth.deps import RequestContext
from atlas.config import get_settings
from atlas.db.session import request_session
from atlas.ingestion.pipeline import relay_outbox
from atlas.rag.llm import FakeLLM, Usage
from atlas.rag.prompt import ABSTAIN_TEXT, WITHHELD_TEXT
from atlas.rag.service import prepare_and_stream
from atlas.rag.surroundings import with_neighbours, with_openings
from helpers import add_member, make_workspace
from test_ingestion_api import ingest, upload


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma = actor("alice"), actor("kim"), actor("emma")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma}


QUESTION = "How many days of annual leave do full-time staff receive?"


async def doc_ready(  # type: ignore[no-untyped-def]
    engine, runtime, org, *, share_with=None, name="leave.md", data=None, title="Leave policy"
):
    t = org["tenant"]
    kwargs = {"data": data} if data else {}
    body = (await upload(org["kim"], t, name=name, title=title, **kwargs)).json()
    assert await ingest(engine, runtime, t, body) == "succeeded"
    if share_with is not None:
        grant = {
            "principal_type": "user",
            "principal_id": await share_with.user_id(),
            "permission": "read",
        }
        await org["kim"].call(
            "PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": [grant]}
        )
        await relay_outbox(engine, runtime)  # let the search index learn who can read it
    return body


async def ask(who, tenant, question=QUESTION, conversation_id=None):  # type: ignore[no-untyped-def]
    payload = {"question": question}
    if conversation_id:
        payload["conversation_id"] = str(conversation_id)
    return await who.call("POST", "/answers", tenant, json=payload)


def parse_sse(raw: str) -> list[tuple[str, dict]]:  # type: ignore[type-arg]
    events = []
    for block in raw.split("\n\n"):
        if block.startswith(":") or not block.strip():
            continue
        name = next(x[7:] for x in block.splitlines() if x.startswith("event: "))
        data = next(x[6:] for x in block.splitlines() if x.startswith("data: "))
        events.append((name, json.loads(data)))
    return events


async def test_a_grounded_answer_is_cited_saved_and_traceable(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    resp = await ask(org["kim"], t)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "complete" and body["citations"] == [1]
    assert "25 days" in body["text"]
    assert body["sources"][0]["title"] == "Leave policy" and body["sources"][0]["cited"] is True
    assert body["model"] == "fake-1"

    convo = (await org["kim"].call("GET", f"/conversations/{body['conversation_id']}", t)).json()
    assert [m["role"] for m in convo["messages"]] == ["user", "assistant"]
    assistant = convo["messages"][1]
    assert assistant["withheld"] is False and assistant["sources"][0]["text"]
    # What the model saw is recorded: prompt version, model and the passage list.
    prompt = runtime.llm.calls[0]
    assert prompt[0].role == "system" and "<passages>" in prompt[-1].content


async def test_forged_citations_are_removed_and_uncited_answers_are_flagged(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(reply=lambda m: "Staff get 25 days [1][7] and extra [9].")
    body = (await ask(org["kim"], t)).json()
    assert body["status"] == "complete" and body["citations"] == [1]
    assert "[7]" not in body["text"] and "[9]" not in body["text"]

    runtime.llm = FakeLLM(reply=lambda m: "Staff get 25 days [9].")
    body = (await ask(org["kim"], t)).json()
    assert body["status"] == "ungrounded" and body["citations"] == []

    runtime.llm = FakeLLM(reply=lambda m: "Staff get 25 days.")
    assert (await ask(org["kim"], t)).json()["status"] == "ungrounded"


async def test_the_model_can_say_it_does_not_know(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(reply=lambda m: "NO_ANSWER")
    body = (await ask(org["kim"], t)).json()
    assert body["status"] == "abstained" and body["text"] == ABSTAIN_TEXT
    assert "NO_ANSWER" not in json.dumps(body)


async def test_no_relevant_passage_means_the_model_is_not_called(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    resp = await ask(org["kim"], t, "What is the airspeed velocity of an unladen swallow?")
    assert resp.json()["status"] == "abstained" and resp.json()["text"] == ABSTAIN_TEXT
    assert runtime.llm.calls == []


async def test_a_document_you_cannot_read_looks_the_same_as_no_document(
    engine, runtime, org
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)  # private to kim
    missing = (
        await ask(org["kim"], t, "What is the airspeed velocity of an unladen swallow?")
    ).json()
    hidden = (await ask(org["emma"], t)).json()
    assert hidden["status"] == "abstained" and hidden["text"] == missing["text"] == ABSTAIN_TEXT
    assert hidden["sources"] == [] and hidden["citations"] == []
    assert runtime.llm.calls == []  # emma's question never reached the model


async def test_stream_events_arrive_in_order_and_the_final_text_is_validated(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(reply=lambda m: "Staff get 25 days of annual leave [1][8].", chunk=5)
    resp = await org["kim"].call("POST", "/answers/stream", t, json={"question": QUESTION})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    names = [n for n, _ in events]
    assert names[:3] == ["meta", "sources", "status"] and names[-1] == "done"
    assert names.count("delta") >= 2
    streamed = "".join(d["text"] for n, d in events if n == "delta")
    assert "[8]" in streamed  # the raw stream is not trusted ...
    done = events[-1][1]
    assert "[8]" not in done["text"] and done["citations"] == [1]  # ... the final text is


async def test_a_bare_no_answer_is_never_streamed(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(reply=lambda m: "NO_ANSWER", chunk=3)
    resp = await org["kim"].call("POST", "/answers/stream", t, json={"question": QUESTION})
    events = parse_sse(resp.text)
    assert not any(n == "delta" for n, _ in events)
    assert events[-1][1]["status"] == "abstained"


async def test_model_failure_midway_is_reported_and_recorded(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(
        reply=lambda m: "Staff get 25 days of annual leave [1].", chunk=4, fail_after=12
    )
    resp = await org["kim"].call("POST", "/answers/stream", t, json={"question": QUESTION})
    events = parse_sse(resp.text)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "llm_failed"
    assert not any(n == "done" for n, _ in events)
    convo_id = events[0][1]["conversation_id"]
    convo = (await org["kim"].call("GET", f"/conversations/{convo_id}", t)).json()
    assert convo["messages"][-1]["status"] == "failed"
    assert "25 days" not in convo["messages"][-1]["content"]  # half an answer is not kept
    # The one-shot endpoint turns the same failure into a proper error response.
    again = await ask(org["kim"], t)
    assert again.status_code == 503 and again.json()["code"] == "llm_failed"


async def test_access_revoked_while_the_model_is_writing_withholds_the_answer(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org, share_with=org["emma"])
    gate = asyncio.Event()

    class Gated(FakeLLM):
        async def stream(self, messages):  # type: ignore[no-untyped-def]
            await gate.wait()
            async for item in super().stream(messages):
                yield item

    runtime.llm = Gated()
    emma_id = uuid.UUID(await org["emma"].user_id())
    ctx = RequestContext(user_id=emma_id, tenant_id=t, role="employee", request_id=None)
    prep, events = await prepare_and_stream(engine, runtime, get_settings(), ctx, QUESTION, None)
    assert prep.sources
    first = [await events.__anext__() for _ in range(3)]  # meta, sources, status
    assert first[-1]["event"] == "status"
    # Kim removes emma's access while the model is still thinking.
    await org["kim"].call("PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": []})
    gate.set()
    rest = [e async for e in events]
    done = rest[-1]
    assert done["event"] == "done" and done["data"]["withheld"] is True
    assert done["data"]["text"] == WITHHELD_TEXT and done["data"]["citations"] == []
    convo = (await org["emma"].call("GET", f"/conversations/{prep.conversation_id}", t)).json()
    assert "25 days" not in json.dumps(convo)


async def test_leaving_midway_records_a_cancelled_answer(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(
        reply=lambda m: "Staff get 25 days of annual leave [1]. " * 5, chunk=4, delay=0.01
    )
    kim_id = uuid.UUID(await org["kim"].user_id())
    ctx = RequestContext(user_id=kim_id, tenant_id=t, role="knowledge_manager", request_id=None)
    prep, events = await prepare_and_stream(engine, runtime, get_settings(), ctx, QUESTION, None)
    seen = []
    async for e in events:
        seen.append(e["event"])
        if e["event"] == "delta":
            break
    await events.aclose()  # what happens when the browser disconnects
    convo = (await org["kim"].call("GET", f"/conversations/{prep.conversation_id}", t)).json()
    assert convo["messages"][-1]["status"] == "cancelled"


async def test_old_answers_disappear_when_access_to_their_source_is_revoked(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org, share_with=org["emma"])
    first = (await ask(org["emma"], t)).json()
    cid = first["conversation_id"]
    visible = (await org["emma"].call("GET", f"/conversations/{cid}", t)).json()
    assert "25 days" in visible["messages"][1]["content"]

    await org["kim"].call("PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": []})
    gone = (await org["emma"].call("GET", f"/conversations/{cid}", t)).json()
    assert gone["messages"][0]["content"] == QUESTION  # her own question stays
    assert gone["messages"][1]["withheld"] is True
    assert gone["messages"][1]["content"] == WITHHELD_TEXT and gone["messages"][1]["sources"] == []
    assert "25 days" not in json.dumps(gone) and "Leave policy" not in json.dumps(gone)

    # A follow-up in that conversation never shows the model the withheld answer. Emma can still
    # read a second document, so the model is called and its prompt can be inspected.
    await doc_ready(
        engine,
        runtime,
        org,
        share_with=org["emma"],
        name="expenses.md",
        title="Expenses",
        data=b"# Expenses\n\nSubmit receipts within 30 days of the purchase.\n",
    )
    runtime.llm.calls.clear()
    follow = (
        await ask(org["emma"], t, "What is the deadline for submitting receipts?", cid)
    ).json()
    assert follow["status"] == "complete"
    prompt = runtime.llm.calls[0]
    assert [m.role for m in prompt] == ["system", "user"]  # no earlier turn at all
    assert all("25 days" not in m.content and WITHHELD_TEXT not in m.content for m in prompt)


async def test_a_deleted_source_document_withholds_the_answer(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org)
    cid = (await ask(org["kim"], t)).json()["conversation_id"]
    assert (
        await org["kim"].call("DELETE", f"/documents/{body['document_id']}", t)
    ).status_code == 204
    convo = (await org["kim"].call("GET", f"/conversations/{cid}", t)).json()
    assert convo["messages"][1]["withheld"] is True and "25 days" not in json.dumps(convo)


async def test_losing_the_ability_to_read_content_withholds_old_answers(
    engine, runtime, org
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org)
    # Shared with the whole workspace, so the grant survives emma becoming an auditor and only
    # the role rule can be what hides her old answer.
    grant = {"principal_type": "workspace", "principal_id": str(t), "permission": "read"}
    await org["kim"].call(
        "PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": [grant]}
    )
    await relay_outbox(engine, runtime)
    cid = (await ask(org["emma"], t)).json()["conversation_id"]
    assert not (await org["emma"].call("GET", f"/conversations/{cid}", t)).json()["messages"][1][
        "withheld"
    ]
    emma_id = await org["emma"].user_id()
    changed = await org["alice"].call("PATCH", f"/members/{emma_id}", t, json={"role": "auditor"})
    assert changed.status_code == 200, changed.text
    convo = await org["emma"].call("GET", f"/conversations/{cid}", t)
    assert convo.json()["messages"][1]["withheld"] is True
    assert "25 days" not in convo.text
    assert (await ask(org["emma"], t)).status_code == 403


async def test_conversations_are_private_even_from_admins(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    cid = (await ask(org["emma"], t)).json()["conversation_id"]
    for other in (org["kim"], org["alice"]):
        assert (await other.call("GET", f"/conversations/{cid}", t)).status_code == 404
        assert (
            await other.call("PATCH", f"/conversations/{cid}", t, json={"title": "x"})
        ).status_code == 404
        assert (await other.call("DELETE", f"/conversations/{cid}", t)).status_code == 404
        assert (await other.call("GET", "/conversations", t)).json()["items"] == []
        assert (await ask(other, t, "And part-time?", cid)).status_code == 404
    assert len((await org["emma"].call("GET", "/conversations", t)).json()["items"]) == 1


async def test_conversations_do_not_cross_workspaces(engine, runtime, org, actor) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    cid = (await ask(org["kim"], t)).json()["conversation_id"]
    other = await make_workspace(org["kim"], "Other")
    assert (await org["kim"].call("GET", f"/conversations/{cid}", other)).status_code == 404
    assert (await org["kim"].call("GET", "/conversations", other)).json()["items"] == []


async def test_auditors_cannot_ask(engine, runtime, org, actor) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    audrey = actor("audrey")
    await add_member(org["alice"], t, audrey, "audrey@example.test", "auditor")
    assert (await ask(audrey, t)).status_code == 403
    resp = await audrey.call("POST", "/answers/stream", t, json={"question": QUESTION})
    assert resp.status_code == 403


async def test_follow_ups_use_the_earlier_question_and_clean_history(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    first = (await ask(org["kim"], t)).json()
    runtime.llm.calls.clear()
    follow = await ask(org["kim"], t, "And when do I submit them?", first["conversation_id"])
    assert follow.status_code == 200
    prompt = runtime.llm.calls[0]
    roles = [m.role for m in prompt]
    assert roles == ["system", "user", "assistant", "user"]
    assert "[1]" not in prompt[2].content  # old passage numbers would confuse the new numbering
    assert prompt[1].content == QUESTION


async def test_open_source_rechecks_permission(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org, share_with=org["emma"])
    answer = (await ask(org["emma"], t)).json()
    chunk = answer["sources"][0]["chunk_id"]
    opened = await org["emma"].call("GET", f"/sources/{chunk}", t)
    assert opened.status_code == 200 and "25 days" in opened.json()["text"]
    assert opened.json()["filename"] == "leave.md"
    await org["kim"].call("PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": []})
    assert (await org["emma"].call("GET", f"/sources/{chunk}", t)).status_code == 404
    assert (await org["emma"].call("GET", f"/sources/{uuid.uuid4()}", t)).status_code == 404


async def test_rename_delete_and_paging(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    ids = [
        (await ask(org["kim"], t, f"{QUESTION} #{i}")).json()["conversation_id"] for i in range(3)
    ]
    page = (await org["kim"].call("GET", "/conversations?limit=2", t)).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = (
        await org["kim"].call("GET", f"/conversations?limit=2&cursor={page['next_cursor']}", t)
    ).json()
    assert len(rest["items"]) == 1 and rest["next_cursor"] is None
    got = {c["id"] for c in page["items"] + rest["items"]}
    assert got == set(ids)
    renamed = await org["kim"].call(
        "PATCH", f"/conversations/{ids[0]}", t, json={"title": "  Leave   rules "}
    )
    assert renamed.json()["title"] == "Leave rules"
    assert (await org["kim"].call("DELETE", f"/conversations/{ids[0]}", t)).status_code == 204
    assert (await org["kim"].call("GET", f"/conversations/{ids[0]}", t)).status_code == 404
    with_sources = await org["kim"].call("GET", "/conversations", t)
    assert len(with_sources.json()["items"]) == 2


async def test_database_rejects_reading_another_users_messages(
    engine, runtime, org, db_admin_dsn
) -> None:  # type: ignore[no-untyped-def]
    """Row-level security backs up the endpoint checks: even a query with no WHERE clause sees
    only the caller's own conversations."""
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    await ask(org["kim"], t)
    await ask(org["emma"], t)
    kim_id = uuid.UUID(await org["kim"].user_id())
    async with request_session(engine, user_id=kim_id, tenant_id=t) as db:
        n = (await db.execute(text("SELECT count(*) FROM messages"))).scalar_one()
        s = (await db.execute(text("SELECT count(*) FROM answer_sources"))).scalar_one()
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        everyone = conn.execute("SELECT count(*) FROM answer_sources").fetchone()[0]  # type: ignore[index]
    assert n == 2 and 0 < s < everyone  # only kim's question and answer, and their passages
    async with request_session(engine, user_id=kim_id) as db:  # no workspace set
        assert (await db.execute(text("SELECT count(*) FROM messages"))).scalar_one() == 0


async def test_unknown_conversation_and_bad_input(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    assert (await ask(org["kim"], t, QUESTION, uuid.uuid4())).status_code == 404
    assert (await ask(org["kim"], t, "")).status_code == 422
    assert (await ask(org["kim"], t, "x" * 2001)).status_code == 422
    unauth = await org["kim"]._client.post("/api/v1/answers", json={"question": "hi"})
    assert unauth.status_code == 401


@pytest.fixture(autouse=True)
def _reset_llm(runtime):  # type: ignore[no-untyped-def]
    runtime.llm = FakeLLM()
    # The production threshold is calibrated for the real embedding model. The hash embedder used
    # in tests scores lower across the board, so tests use a threshold suited to it.
    settings = get_settings()
    original = settings.answer_min_similarity
    settings.answer_min_similarity = 0.55
    yield
    settings.answer_min_similarity = original


async def _two_turn_setup(engine, runtime, org, monkeypatch):  # type: ignore[no-untyped-def]
    """Emma reads documents A (leave) and B (expenses). Turn 1 draws on A. Turn 2 is about B, but
    the model restates turn 1 from the history it is shown, and retrieval never returns A."""
    t = org["tenant"]
    a = await doc_ready(engine, runtime, org, share_with=org["emma"])
    await doc_ready(
        engine,
        runtime,
        org,
        share_with=org["emma"],
        name="expenses.md",
        title="Expenses",
        data=b"# Expenses\n\nSubmit receipts within 30 days of the purchase.\n",
    )
    first = (await ask(org["emma"], t)).json()
    assert first["status"] == "complete" and "25 days" in first["text"]

    import atlas.rag.retrieve as retrieval

    original = retrieval.search_chunks

    async def only_expenses(db, rt, ctx, query, limit, scope=None):  # type: ignore[no-untyped-def]
        return [
            h
            for h in await original(db, rt, ctx, query, limit)
            if h.document_title != "Leave policy"
        ]

    monkeypatch.setattr(retrieval, "search_chunks", only_expenses)

    def restate(messages):  # type: ignore[no-untyped-def]
        earlier = next((m.content for m in messages if m.role == "assistant"), "")
        return f"As I said before: {earlier} Receipts are due in 30 days [1]."

    runtime.llm = FakeLLM(reply=restate)
    return a, first


async def test_an_answer_that_restates_history_is_withheld_when_the_original_source_is_revoked(  # type: ignore[no-untyped-def]
    engine, runtime, org, monkeypatch
) -> None:
    t = org["tenant"]
    a, first = await _two_turn_setup(engine, runtime, org, monkeypatch)
    follow = (
        await ask(
            org["emma"],
            t,
            "What is the deadline for submitting receipts?",
            first["conversation_id"],
        )
    ).json()
    assert follow["status"] == "complete" and "25 days" in follow["text"]  # restated from history
    assert [s["title"] for s in follow["sources"]] == ["Expenses"]  # A is not one of its citations
    convo_id = first["conversation_id"]
    shown = (await org["emma"].call("GET", f"/conversations/{convo_id}", t)).json()
    assert [m["withheld"] for m in shown["messages"] if m["role"] == "assistant"] == [False, False]
    assert all(s["title"] != "Leave policy" for s in shown["messages"][-1]["sources"])

    await org["kim"].call("PUT", f"/documents/{a['document_id']}/acl", t, json={"grants": []})
    after = (await org["emma"].call("GET", f"/conversations/{convo_id}", t)).json()
    assistants = [m for m in after["messages"] if m["role"] == "assistant"]
    assert [m["withheld"] for m in assistants] == [True, True]  # the restating turn goes too
    assert "25 days" not in json.dumps(after)


async def test_history_access_is_rechecked_while_the_next_answer_is_written(  # type: ignore[no-untyped-def]
    engine, runtime, org, monkeypatch
) -> None:
    t = org["tenant"]
    a, first = await _two_turn_setup(engine, runtime, org, monkeypatch)
    gate = asyncio.Event()
    inner = runtime.llm

    class Gated(FakeLLM):
        async def stream(self, messages):  # type: ignore[no-untyped-def]
            await gate.wait()
            async for item in inner.stream(messages):
                yield item

    runtime.llm = Gated()
    emma_id = uuid.UUID(await org["emma"].user_id())
    ctx = RequestContext(user_id=emma_id, tenant_id=t, role="employee", request_id=None)
    prep, events = await prepare_and_stream(
        engine,
        runtime,
        get_settings(),
        ctx,
        "What is the deadline for submitting receipts?",
        uuid.UUID(first["conversation_id"]),
    )
    assert prep.history and prep.inherited  # turn 1 is being passed to the model
    for _ in range(3):
        await events.__anext__()
    await org["kim"].call("PUT", f"/documents/{a['document_id']}/acl", t, json={"grants": []})
    gate.set()
    done = [e async for e in events][-1]
    assert done["data"]["withheld"] is True and "25 days" not in done["data"]["text"]


async def test_an_answer_with_no_recorded_sources_is_not_shown(
    engine, runtime, org, db_admin_dsn
) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    cid = (await ask(org["kim"], t)).json()["conversation_id"]
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM answer_sources")
    convo = (await org["kim"].call("GET", f"/conversations/{cid}", t)).json()
    assert convo["messages"][1]["withheld"] is True and "25 days" not in json.dumps(convo)


async def test_closing_the_http_stream_records_a_cancelled_answer(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    """The real path: the client goes away while the heartbeat wrapper is reading from the model."""
    from atlas.api.v1.answers import _with_heartbeat

    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(
        reply=lambda m: "Staff get 25 days of annual leave [1]. " * 8, chunk=4, delay=0.02
    )
    kim_id = uuid.UUID(await org["kim"].user_id())
    ctx = RequestContext(user_id=kim_id, tenant_id=t, role="knowledge_manager", request_id=None)
    prep, events = await prepare_and_stream(engine, runtime, get_settings(), ctx, QUESTION, None)
    stream = _with_heartbeat(events)
    chunks = []
    async for raw in stream:
        chunks.append(raw)
        if b"event: delta" in raw:
            break
    await stream.aclose()  # no "already running" error, and the answer is recorded
    convo = (await org["kim"].call("GET", f"/conversations/{prep.conversation_id}", t)).json()
    assert convo["messages"][-1]["status"] == "cancelled"


async def test_cancelling_the_serving_task_records_a_cancelled_answer(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    from atlas.api.v1.answers import _with_heartbeat

    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(
        reply=lambda m: "Staff get 25 days of annual leave [1]. " * 8, chunk=4, delay=0.02
    )
    kim_id = uuid.UUID(await org["kim"].user_id())
    ctx = RequestContext(user_id=kim_id, tenant_id=t, role="knowledge_manager", request_id=None)
    prep, events = await prepare_and_stream(engine, runtime, get_settings(), ctx, QUESTION, None)
    seen = asyncio.Event()

    async def serve() -> None:
        async for raw in _with_heartbeat(events):
            if b"event: delta" in raw:
                seen.set()

    task = asyncio.ensure_future(serve())
    await asyncio.wait_for(seen.wait(), 10)
    task.cancel()  # what the server does when the browser disconnects
    await asyncio.sleep(0)
    task.cancel()  # and a second time, when the server is shutting down as well
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.3)  # the save runs in a task the cancellation cannot interrupt
    convo = (await org["kim"].call("GET", f"/conversations/{prep.conversation_id}", t)).json()
    assert convo["messages"][-1]["status"] == "cancelled"


async def test_a_follow_up_is_searched_as_the_question_the_model_rewrote(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    """Only the caller's earlier question is sent, and the rewrite's tokens are counted."""
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    searched: list[str] = []
    asked: list[str] = []

    class Model(FakeLLM):
        async def stream(self, messages):  # type: ignore[no-untyped-def]
            if "You rewrite" in messages[0].content:
                asked.append(messages[-1].content)
                yield "How many days of annual leave are there?"
                yield Usage(1000, 10)
                return
            async for item in super().stream(messages):
                yield item

    class Recording:
        async def rerank(self, query, hits):  # type: ignore[no-untyped-def]
            searched.append(query)
            return hits

    runtime.llm, runtime.reranker = Model(), Recording()
    settings = get_settings()
    settings.rewrite_follow_ups = True
    try:
        first = (await ask(org["kim"], t)).json()
        assert asked == []
        second = await ask(
            org["kim"], t, question="And then?", conversation_id=first["conversation_id"]
        )
        assert second.status_code == 200, second.text
    finally:
        settings.rewrite_follow_ups = False
    assert searched[-1] == "How many days of annual leave are there?"
    assert QUESTION in asked[0] and "25 days" not in asked[0]
    async with request_session(engine, tenant_id=t) as db:
        counts = (
            (await db.execute(text("SELECT prompt_tokens FROM usage_events ORDER BY created_at")))
            .scalars()
            .all()
        )
    assert counts[-1] >= 1000 > counts[0]


async def test_a_reranker_can_reorder_what_the_model_sees(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    seen: list[str] = []

    class Reverse:
        async def rerank(self, question, hits):  # type: ignore[no-untyped-def]
            seen.append(question)
            return list(reversed(hits))

    runtime.reranker = Reverse()
    assert (await ask(org["kim"], t)).status_code == 200
    assert seen == [QUESTION]


async def test_surroundings_come_from_the_same_document_and_workspace_only(  # type: ignore[no-untyped-def]
    engine, runtime, org, actor
) -> None:
    def paragraphs(word: str) -> bytes:
        parts = [f"{word} part {n}. " + f"filler {word} {n} " * 60 for n in range(4)]
        return ("# Rules\n\n## Limits\n\n" + "\n\n".join(parts)).encode()

    body = await doc_ready(engine, runtime, org, name="a.md", data=paragraphs("mine"), title="A")
    await doc_ready(engine, runtime, org, name="b.md", data=paragraphs("other"), title="B")
    async with request_session(engine, tenant_id=org["tenant"]) as db:
        rows = (
            await db.execute(
                text("SELECT id, text FROM chunks WHERE document_id = :d ORDER BY ordinal"),
                {"d": body["document_id"]},
            )
        ).all()
        hit = Hit(
            chunk_id=rows[2].id,
            document_id=body["document_id"],
            document_title="A",
            section=None,
            page=None,
            text=rows[2].text,
            score=1.0,
        )
        wider = (await with_neighbours(db, [hit], 10_000))[0]
        opened = (await with_openings(db, [hit], 40))[0]
    assert "mine part 1." in wider.text and "mine part 3." in wider.text
    assert "other" not in wider.text
    assert opened.text.startswith("(The document begins: ") and "mine part 0." in opened.text

    elsewhere = await make_workspace(actor("alice"), "Globex")
    async with request_session(engine, tenant_id=elsewhere) as db:
        assert (await with_neighbours(db, [hit], 10_000)) == [hit]
        assert (await with_openings(db, [hit], 40)) == [hit]


@pytest.mark.parametrize(
    "change",
    ["UPDATE tenant_memberships SET role = 'auditor'", "DELETE FROM tenant_memberships"],
    ids=["made an auditor", "removed"],
)
async def test_losing_your_place_while_the_model_is_writing_withholds_the_answer(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, change
) -> None:
    """The role is read when the request starts, and writing can take minutes. The document
    stays shared with the whole workspace, so only the membership check can stop the answer."""
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org)
    grant = {"principal_type": "workspace", "principal_id": None, "permission": "read"}
    await org["kim"].call(
        "PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": [grant]}
    )
    await relay_outbox(engine, runtime)
    emma = await org["emma"].user_id()

    def lose_place(messages):  # type: ignore[no-untyped-def]
        with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
            conn.execute(f"{change} WHERE user_id = %s", [emma])  # noqa: S608
        return "Staff get 25 days of annual leave [1]."

    runtime.llm = FakeLLM(reply=lose_place)
    answer = (await ask(org["emma"], t)).json()
    assert answer["withheld"] is True and answer["status"] == "cancelled", answer
    assert answer["text"] == WITHHELD_TEXT and answer["sources"] == []
