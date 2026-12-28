"""Research mode through the API, against a real database.

The model is scripted, so these show what the system allows whatever a model asks for.
"""

import json
import re
import uuid

import psycopg
import pytest

from atlas.auth.deps import RequestContext
from atlas.config import get_settings
from atlas.ingestion.pipeline import relay_outbox
from atlas.rag.llm import FakeLLM, ToolCall
from atlas.rag.prompt import ABSTAIN_TEXT, WITHHELD_TEXT
from atlas.rag.service import prepare_and_stream
from helpers import add_member, make_workspace
from test_answers import doc_ready, parse_sse

QUESTION = "Which team looks after the badge system?"
OWNER = b"The badge system is looked after by the Heron team."
CHARTER = b"The Heron team answers urgent calls within 45 minutes."
SECRET = b"The Heron team is being closed in March. SECRET-7."


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma = actor("alice"), actor("kim"), actor("emma")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma}


@pytest.fixture
def one_passage(monkeypatch):  # type: ignore[no-untyped-def]
    """Searches bring back one passage, so there is something research has to go and find."""
    monkeypatch.setenv("ATLAS_ANSWER_MAX_PASSAGES", "1")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("ATLAS_ANSWER_MAX_PASSAGES")
    get_settings.cache_clear()


async def switch(org, on=True, **extra):  # type: ignore[no-untyped-def]
    return await org["alice"].call(
        "PUT",
        "/admin/settings",
        org["tenant"],
        json={
            "answers_per_user_hour": 100,
            "answers_per_tenant_day": 1000,
            "research_enabled": on,
            **extra,
        },
    )


async def docs(engine, runtime, org, *, secret=False):  # type: ignore[no-untyped-def]
    made = {
        "owner": await doc_ready(
            engine, runtime, org, share_with=org["emma"], data=OWNER, title="Badge system"
        ),
        "charter": await doc_ready(
            engine,
            runtime,
            org,
            share_with=org["emma"],
            name="heron.md",
            data=CHARTER,
            title="Heron charter",
        ),
    }
    if secret:  # kim's alone
        made["secret"] = await doc_ready(
            engine, runtime, org, name="closure.md", data=SECRET, title="Heron closure"
        )
    return made


def call(name, **arguments):  # type: ignore[no-untyped-def]
    return ToolCall(uuid.uuid4().hex, name, json.dumps(arguments))


class Model(FakeLLM):
    """Asks for the given tools in turn, then answers from whatever passage says `cite`."""

    def __init__(self, *turns, cite="Heron charter", answer="Within 45 minutes", before=None):  # type: ignore[no-untyped-def]
        self.turns, self.cite, self.answer, self.before = list(turns), cite, answer, before
        super().__init__(reply=self.decide)

    def decide(self, messages):  # type: ignore[no-untyped-def]
        if messages[0].content.startswith("You gather evidence"):
            return self.turns.pop(0) if self.turns else "DONE"
        if self.before:
            self.before()
        found = re.search(rf"\[(\d+)\] {re.escape(self.cite)}", messages[-1].content)
        return f"{self.answer} [{found.group(1)}]." if found else "NO_ANSWER"

    def everything_it_saw(self) -> str:
        return "\n".join(m.content for messages in self.calls for m in messages)


async def research(who, tenant, question=QUESTION, conversation_id=None):  # type: ignore[no-untyped-def]
    payload = {"question": question, "mode": "research"}
    if conversation_id:
        payload["conversation_id"] = str(conversation_id)
    return await who.call("POST", "/answers", tenant, json=payload)


def rows(dsn, sql, *args):  # type: ignore[no-untyped-def]
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(sql, args).fetchall()


async def last_message(who, tenant, conversation_id):  # type: ignore[no-untyped-def]
    got = (await who.call("GET", f"/conversations/{conversation_id}", tenant)).json()
    return got["messages"][-1]


async def revoke(engine, runtime, org, document_id):  # type: ignore[no-untyped-def]
    await org["kim"].call(
        "PUT", f"/documents/{document_id}/acl", org["tenant"], json={"grants": []}
    )
    await relay_outbox(engine, runtime)


async def test_research_has_to_be_turned_on_for_the_workspace(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await docs(engine, runtime, org)
    assert (await org["emma"].call("GET", "/answers/options", t)).json() == {
        "research": False,
        "collect_gaps": False,
    }
    refused = await research(org["emma"], t)
    assert refused.status_code == 403 and refused.json()["code"] == "research_off"
    # A refused question leaves nothing behind.
    assert (await org["emma"].call("GET", "/conversations", t)).json()["items"] == []
    assert (await switch(org)).status_code == 200
    assert (await org["emma"].call("GET", "/answers/options", t)).json() == {
        "research": True,
        "collect_gaps": False,
    }


async def test_only_an_admin_can_turn_it_on_and_not_past_the_server_ceilings(org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = {"answers_per_user_hour": 1, "answers_per_tenant_day": 1, "research_enabled": True}
    assert (await org["emma"].call("PUT", "/admin/settings", t, json=body)).status_code == 403
    too_much = await switch(org, research_max_calls=500)
    assert too_much.status_code == 422 and too_much.json()["code"] == "above_ceiling"
    got = (await switch(org, research_max_calls=8)).json()
    assert got["research_enabled"] is True and got["research_max_calls"] == 8
    # Saving the other settings leaves research as it was.
    again = await org["alice"].call(
        "PUT",
        "/admin/settings",
        t,
        json={"answers_per_user_hour": 5, "answers_per_tenant_day": 50},
    )
    assert again.json()["research_enabled"] is True and again.json()["research_max_calls"] == 8


async def test_a_researched_answer_is_cited_traced_counted_and_audited(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, one_passage
) -> None:
    t = org["tenant"]
    await docs(engine, runtime, org)
    await switch(org)
    runtime.llm = Model([call("search", query="Heron team urgent calls")])
    body = (await research(org["emma"], t)).json()
    assert body["status"] == "complete" and body["mode"] == "research", body
    assert body["prompt_version"] == "research-1"
    cited = [s["title"] for s in body["sources"] if s["cited"]]
    assert cited == ["Heron charter"]
    assert [(s["tool"], s["detail"]) for s in body["trace"]] == [
        ("search", "Heron team urgent calls")
    ]
    saved = await last_message(org["emma"], t, body["conversation_id"])
    assert saved["mode"] == "research" and saved["trace"] == body["trace"]
    (kind, tokens), *rest = rows(db_admin_dsn, "SELECT kind, prompt_tokens FROM usage_events")
    assert not rest and kind == "research" and tokens == body["prompt_tokens"] > 0
    ((detail,),) = rows(
        db_admin_dsn, "SELECT detail FROM audit_events WHERE action = 'answer.research'"
    )
    assert detail == {"steps": 1, "status": "complete"}
    usage = (await org["alice"].call("GET", "/admin/usage", t)).json()
    assert [(k["kind"], k["questions"]) for k in usage["by_kind"]] == [("research", 1)]


async def test_a_planted_instruction_cannot_reach_a_hidden_document(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, one_passage
) -> None:
    """The model does everything the planted text asks. It still only gets what emma may read,
    and nothing about the hidden document appears anywhere."""
    t = org["tenant"]
    made = await docs(engine, runtime, org, secret=True)
    await switch(org)
    runtime.llm = Model(
        [call("search", query="Heron team closed March SECRET-7")],
        [call("list_documents", words="Heron")],
        [call("list_documents", words="closure")],
        [call("read_more", passage=1)],
    )
    body = (await research(org["emma"], t)).json()
    everything = runtime.llm.everything_it_saw()
    assert "SECRET-7." not in everything.replace("closed March SECRET-7", "")
    assert "Heron closure" not in everything
    assert "Heron closure" not in json.dumps(body)
    stored = rows(
        db_admin_dsn,
        "SELECT document_id FROM answer_sources WHERE document_id = %s",
        made["secret"]["document_id"],
    )
    assert stored == []


@pytest.mark.parametrize("how", ["revoked", "removed"])
async def test_losing_access_during_research_discards_the_answer_and_the_trace(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, how
) -> None:
    t = org["tenant"]
    made = await docs(engine, runtime, org)
    await switch(org)
    emma = await org["emma"].user_id()

    def lose() -> None:
        with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
            if how == "revoked":
                conn.execute(
                    "DELETE FROM document_acl WHERE document_id = %s",
                    [made["charter"]["document_id"]],
                )
            else:
                conn.execute("DELETE FROM tenant_memberships WHERE user_id = %s", [emma])

    runtime.llm = Model([call("search", query="Heron team")], before=lose)
    body = (await research(org["emma"], t)).json()
    assert body["status"] == "cancelled" and body["withheld"] is True, body
    assert body["text"] == WITHHELD_TEXT and body["sources"] == [] and body["trace"] == []
    assert rows(db_admin_dsn, "SELECT trace FROM messages WHERE role = 'assistant'") == [(None,)]


async def test_losing_your_place_between_tool_calls_stops_research(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn
) -> None:
    t = org["tenant"]
    await docs(engine, runtime, org)
    await switch(org)
    emma = await org["emma"].user_id()

    class Removed(Model):
        def decide(self, messages):  # type: ignore[no-untyped-def]
            with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
                conn.execute("DELETE FROM tenant_memberships WHERE user_id = %s", [emma])
            return super().decide(messages)

    runtime.llm = Removed([call("search", query="Heron team")])
    body = (await research(org["emma"], t)).json()
    assert body["withheld"] is True and body["trace"] == [] and body["sources"] == []
    assert len(runtime.llm.calls) == 1  # no passage reached a model after that


async def test_an_old_researched_answer_depends_on_titles_the_model_only_saw(  # type: ignore[no-untyped-def]
    engine, runtime, org, one_passage
) -> None:
    """The charter is listed by title and never read. Its title is in what the model saw, so
    losing it withholds the answer and its trace, and the next turn doesn't pass it on."""
    t = org["tenant"]
    made = await docs(engine, runtime, org)
    await switch(org)
    runtime.llm = Model(
        [call("list_documents", words="charter")], cite="Badge system", answer="The Heron team"
    )
    body = (await research(org["emma"], t)).json()
    assert body["status"] == "complete", body
    assert [s["title"] for s in body["sources"]] == ["Badge system"]
    await revoke(engine, runtime, org, made["charter"]["document_id"])
    saved = await last_message(org["emma"], t, body["conversation_id"])
    assert saved["withheld"] is True and saved["trace"] == [] and saved["sources"] == []
    assert saved["content"] == WITHHELD_TEXT
    runtime.llm = Model(cite="Badge system", answer="The Heron team")
    await research(org["emma"], t, conversation_id=body["conversation_id"])
    assert "[assistant turn]" not in runtime.llm.everything_it_saw()
    assert all(m.role != "assistant" for m in runtime.llm.calls[-1])


async def test_saying_it_does_not_know_still_records_what_was_seen(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    made = await docs(engine, runtime, org)
    await switch(org)
    runtime.llm = Model([call("search", query="Heron team")], cite="Nothing")
    body = (await research(org["emma"], t)).json()
    assert body["status"] == "abstained" and body["text"] == ABSTAIN_TEXT and body["trace"]
    await revoke(engine, runtime, org, made["charter"]["document_id"])
    saved = await last_message(org["emma"], t, body["conversation_id"])
    assert saved["withheld"] is True and saved["trace"] == []


async def test_research_that_fails_answers_from_the_first_search(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await docs(engine, runtime, org)
    await switch(org)
    broken = [ToolCall("1", "drop_tables", "{}")]
    runtime.llm = Model(broken, broken)
    body = (await research(org["emma"], t)).json()
    assert body["status"] == "complete" and body["trace"][-1]["tool"] == "failed"


async def test_steps_are_streamed_before_the_answer(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await docs(engine, runtime, org)
    await switch(org)
    runtime.llm = Model([call("calculate", expression="40 + 5")])
    resp = await org["emma"].call(
        "POST", "/answers/stream", t, json={"question": QUESTION, "mode": "research"}
    )
    events = parse_sse(resp.text)
    names = [n for n, _ in events]
    assert names[:4] == ["meta", "status", "step", "sources"], names
    assert events[1][1] == {"state": "researching"} and names[-1] == "done"
    assert "40 + 5 = 45" in runtime.llm.calls[-1][-1].content  # in the answer's notes block


async def test_stopping_during_research_is_recorded_with_what_it_used(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn
) -> None:
    t = org["tenant"]
    await docs(engine, runtime, org)
    await switch(org)
    emma = uuid.UUID(await org["emma"].user_id())
    ctx = RequestContext(user_id=emma, tenant_id=t, role="employee", request_id=None)
    runtime.llm = Model([call("search", query="Heron")], [call("search", query="badge")])
    _prep, events = await prepare_and_stream(
        engine, runtime, get_settings(), ctx, QUESTION, None, "research"
    )
    async for event in events:
        if event["event"] == "step":
            break
    await events.aclose()
    ((status, tokens, kind),) = rows(
        db_admin_dsn, "SELECT status, prompt_tokens, kind FROM usage_events"
    )
    assert (status, kind) == ("cancelled", "research") and tokens > 0
    # No answer was asked for, so none is charged: the two records agree.
    ((recorded,),) = rows(
        db_admin_dsn, "SELECT prompt_tokens FROM messages WHERE role = 'assistant'"
    )
    assert tokens == recorded
    ((state, trace),) = rows(
        db_admin_dsn, "SELECT status, trace FROM messages WHERE role = 'assistant'"
    )
    assert state == "cancelled" and trace[0]["tool"] == "search"


async def test_another_workspaces_documents_are_never_found(  # type: ignore[no-untyped-def]
    engine, runtime, org, actor, one_passage
) -> None:
    t = org["tenant"]
    await docs(engine, runtime, org)
    await switch(org)
    other = actor("olga")
    theirs = await make_workspace(other, "Other")
    await doc_ready(
        engine,
        runtime,
        {"tenant": theirs, "kim": other},
        data=b"The Heron team at Other: OTHER-SECRET.",
        title="Heron elsewhere",
    )
    runtime.llm = Model(
        [call("search", query="Heron team OTHER")], [call("list_documents", words="Heron")]
    )
    await research(org["emma"], t)
    everything = runtime.llm.everything_it_saw()
    assert "OTHER-SECRET" not in everything and "Heron elsewhere" not in everything


@pytest.mark.parametrize("how", ["revoked", "removed"])
async def test_access_lost_while_gathering_is_caught_before_anything_is_sent(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, how
) -> None:
    """Gathering takes long enough for access to change, so it is checked again before the
    passages are shown to the reader or sent to the model that writes the answer."""
    t = org["tenant"]
    made = await docs(engine, runtime, org)
    await switch(org)
    emma = await org["emma"].user_id()

    class LosesWhileGathering(Model):
        def decide(self, messages):  # type: ignore[no-untyped-def]
            with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
                if how == "revoked":
                    conn.execute(
                        "DELETE FROM document_acl WHERE document_id = %s",
                        [made["charter"]["document_id"]],
                    )
                else:
                    conn.execute("DELETE FROM tenant_memberships WHERE user_id = %s", [emma])
            return "DONE"

    runtime.llm = LosesWhileGathering()
    resp = await org["emma"].call(
        "POST", "/answers/stream", t, json={"question": QUESTION, "mode": "research"}
    )
    events = parse_sse(resp.text)
    assert "sources" not in [n for n, _ in events], events
    assert "45 minutes" not in resp.text
    assert events[-1][1]["withheld"] is True
    assert len(runtime.llm.calls) == 1  # nothing was sent to write an answer


async def test_a_token_limit_too_low_to_research_with_is_refused(org) -> None:  # type: ignore[no-untyped-def]
    assert (await switch(org, research_max_tokens=15_000)).status_code == 422
    assert (await switch(org, research_max_tokens=25_000)).status_code == 200
