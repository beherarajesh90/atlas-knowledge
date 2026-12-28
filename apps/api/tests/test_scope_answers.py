"""Asking within a scope: what the model is shown, what research can reach, what a later turn
may repeat, and what is remembered about where a question looked."""

# The fixtures are imported from other modules, which ruff reads as redefinitions.
# ruff: noqa: F811

import json
import uuid

import psycopg

from atlas.auth.deps import RequestContext
from atlas.config import get_settings
from atlas.rag import scope as scoping
from atlas.rag.history import OUT_OF_SCOPE
from atlas.rag.llm import FakeLLM
from atlas.rag.prompt import ABSTAIN_TEXT
from atlas.rag.tools import Toolbox
from test_answers import QUESTION, doc_ready, org, parse_sse  # noqa: F401  (org is a fixture)
from test_scope import collection, two  # noqa: F401  (two is a fixture)


async def ask(o, scope=None, question=QUESTION, conversation_id=None, who="kim"):  # type: ignore[no-untyped-def]
    body = {"question": question}
    if scope is not None:
        body["scope"] = scope
    if conversation_id:
        body["conversation_id"] = str(conversation_id)
    return await o[who].call("POST", "/answers", o["tenant"], json=body)


async def conversation(o, conversation_id, who="kim"):  # type: ignore[no-untyped-def]
    r = await o[who].call("GET", f"/conversations/{conversation_id}", o["tenant"])
    assert r.status_code == 200, r.text
    return r.json()["messages"]


async def test_an_answer_draws_only_on_the_scope(two, runtime) -> None:  # type: ignore[no-untyped-def]
    r = await ask(two, {"collection_ids": [two["in"]]})
    assert r.status_code == 200, r.text
    assert [s["title"] for s in r.json()["sources"]] == ["India leave"]
    prompt = json.dumps([m.content for m in runtime.llm.calls[-1]])
    assert "24 days" in prompt and "15 days" not in prompt


async def test_the_stream_takes_a_scope_too(two) -> None:  # type: ignore[no-untyped-def]
    r = await two["kim"].call(
        "POST",
        "/answers/stream",
        two["tenant"],
        json={"question": QUESTION, "scope": {"document_id": two["us"]}},
    )
    sources = next(d for n, d in parse_sse(r.text) if n == "sources")["sources"]
    assert [s["title"] for s in sources] == ["US leave"]


async def test_nothing_in_scope_abstains_without_naming_it(two, runtime) -> None:  # type: ignore[no-untyped-def]
    empty = await collection(two, "Project Nightjar", [])
    body = (await ask(two, {"collection_ids": [empty]})).json()
    assert body["status"] == "abstained" and body["text"] == ABSTAIN_TEXT
    assert runtime.llm.calls == []


async def test_a_refused_scope_costs_nothing_and_leaves_nothing(two, runtime) -> None:  # type: ignore[no-untyped-def]
    for who, scope in (
        ("emma", {"collection_ids": [two["usa"]]}),
        ("emma", {"document_id": two["us"]}),
        ("kim", {"collection_ids": [str(uuid.uuid4())]}),
    ):
        r = await ask(two, scope, who=who)
        assert r.status_code == 404, (who, scope)
    assert runtime.llm.calls == []
    for who in ("emma", "kim"):
        r = await two[who].call("GET", "/conversations", two["tenant"])
        assert r.json()["items"] == []


async def test_narrowing_drops_the_earlier_answer_but_keeps_the_question(two, runtime) -> None:  # type: ignore[no-untyped-def]
    runtime.llm = FakeLLM(reply=lambda m: "India gives 24 days and the US gives 15 [1][2].")
    first = (await ask(two, question="How much annual leave do staff get?")).json()
    assert first["status"] == "complete"

    runtime.llm = FakeLLM(reply=lambda m: "India gives 24 days [1].")
    r = await ask(
        two,
        {"collection_ids": [two["in"]]},
        question="And how much annual leave exactly?",
        conversation_id=first["conversation_id"],
    )
    assert r.status_code == 200, r.text
    shown = [m.content for m in runtime.llm.calls[-1]]
    assert "How much annual leave do staff get?" in shown
    assert OUT_OF_SCOPE in shown
    assert "the US gives 15" not in json.dumps(shown)


async def test_an_earlier_answer_inside_the_scope_is_still_shown(two, runtime) -> None:  # type: ignore[no-untyped-def]
    runtime.llm = FakeLLM(reply=lambda m: "Staff in India get 24 days [1].")
    india = {"collection_ids": [two["in"]]}
    first = (await ask(two, india)).json()
    await ask(two, india, conversation_id=first["conversation_id"])
    shown = [m.content for m in runtime.llm.calls[-1]]
    assert "Staff in India get 24 days ." in shown or "Staff in India get 24 days." in shown
    assert OUT_OF_SCOPE not in shown


async def test_research_tools_stay_inside_the_scope(two, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    t = two["tenant"]
    ctx = RequestContext(
        user_id=uuid.UUID(await two["kim"].user_id()),
        tenant_id=t,
        role="knowledge_manager",
        request_id="test",
    )
    handbook = b"".join(
        f"# Part {n}\n\nAnnual leave rule number {n} applies to part {n}.\n\n".encode()
        for n in range(1, 5)
    )
    await doc_ready(engine, runtime, two, data=handbook, title="Leave handbook")
    wide = Toolbox(engine, runtime, ctx, get_settings())
    narrow = Toolbox(engine, runtime, ctx, get_settings(), scoping.Scope((uuid.UUID(two["in"]),)))
    assert [title for _, title in (await narrow.list_documents("leave"))[0]] == ["India leave"]
    found = await narrow.search("annual leave")
    assert {s.title for s in found} == {"India leave"}
    outside = next(s for s in await wide.search("leave rule") if s.title == "Leave handbook")
    assert await wide.read_more(outside, []), "the passage has neighbours to read"
    assert await narrow.read_more(outside, []) == []

    # The document leaves the collection while the question runs: dropped, with no error.
    await two["kim"].call(
        "PUT", f"/documents/{two['india']}/collections", t, json={"collection_ids": []}
    )
    assert await narrow.search("annual leave") == []
    assert (await narrow.list_documents("leave"))[0] == []


async def test_history_names_only_what_the_reader_may_see_today(two, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    t = two["tenant"]
    secret = await collection(two, "Project Nightjar", [two["india"]])
    first = (await ask(two, {"collection_ids": [secret, two["usa"]]}, who="kim")).json()
    cid = first["conversation_id"]
    await ask(two, {"document_id": two["us"]}, conversation_id=cid)
    await ask(two, conversation_id=cid)

    asked = [m for m in await conversation(two, cid) if m["role"] == "user"]
    assert [c["name"] for c in asked[0]["scope"]["collections"]] == ["Project Nightjar", "USA"]
    assert asked[1]["scope"]["document"]["title"] == "US leave"
    assert asked[2]["scope"] is None

    assert (await two["kim"].call("DELETE", f"/collections/{secret}", t)).status_code == 204
    assert (await two["kim"].call("DELETE", f"/documents/{two['us']}", t)).status_code == 204
    after = [m for m in await conversation(two, cid) if m["role"] == "user"]
    assert after[0]["scope"]["collections"] == [
        {"id": secret, "name": None},
        {"id": two["usa"], "name": "USA"},
    ]
    assert after[1]["scope"]["document"] == {"id": two["us"], "title": None}

    with psycopg.connect(db_admin_dsn) as conn:
        stored = conn.execute("SELECT content, scope::text FROM messages").fetchall()
        events = conn.execute("SELECT detail::text FROM audit_events").fetchall()
    assert "Nightjar" not in str(stored) and "Nightjar" not in str(events)
