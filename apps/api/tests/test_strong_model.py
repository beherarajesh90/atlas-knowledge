"""The second model: asked exactly when the first says it can't answer and search passed."""

# ruff: noqa: F811

import pytest
from sqlalchemy import text

from atlas.config import get_settings
from atlas.db.session import request_session
from atlas.rag.llm import FakeLLM
from atlas.rag.prompt import ABSTAIN_TEXT
from test_answers import QUESTION, doc_ready, org, parse_sse  # noqa: F401  (org is a fixture)


@pytest.fixture
async def models(client, runtime, engine, org, monkeypatch):  # type: ignore[no-untyped-def]
    """A server with a second model, one document, and both models scripted."""
    settings = get_settings().model_copy(
        update={"llm_strong_model": "big", "llm_allowed_models": "big"}
    )
    client._transport.app.dependency_overrides[get_settings] = lambda: settings
    runtime.llm = FakeLLM(reply=lambda m: "NO_ANSWER", model="small")
    big = FakeLLM(reply=lambda m: "Staff receive 25 days. [1]", model="big")
    monkeypatch.setattr(runtime, "llm_for", lambda name: big if name == "big" else runtime.llm)
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    org["big"] = big
    return org


async def switch(o, on=True):  # type: ignore[no-untyped-def]
    r = await o["alice"].call(
        "PUT",
        "/admin/settings",
        o["tenant"],
        json={"answers_per_user_hour": 60, "answers_per_tenant_day": 2000, "retry_refusals": on},
    )
    assert r.status_code == 200, r.text
    assert r.json()["strong_model"] == "big"


async def ask(o, question=QUESTION, path="/answers", who="kim"):  # type: ignore[no-untyped-def]
    r = await o[who].call("POST", path, o["tenant"], json={"question": question})
    assert r.status_code == 200, r.text
    return r


async def usage_rows(engine, o):  # type: ignore[no-untyped-def]
    async with request_session(
        engine, user_id=await o["kim"].user_id(), tenant_id=o["tenant"]
    ) as db:
        return (
            await db.execute(
                text(
                    "SELECT model, status, prompt_tokens, completion_tokens FROM usage_events"
                    " ORDER BY created_at"
                )
            )
        ).all()


async def test_off_by_default(models) -> None:  # type: ignore[no-untyped-def]
    body = (await ask(models)).json()
    assert body["status"] == "abstained" and body["model"] == "small"
    assert models["big"].calls == []


async def test_a_refusal_is_asked_once_more_and_both_calls_are_counted(  # type: ignore[no-untyped-def]
    models, runtime, engine
) -> None:
    await switch(models)
    body = (await ask(models)).json()
    assert body["status"] == "complete" and body["model"] == "big" and body["citations"] == [1]
    assert len(runtime.llm.calls) == 1 and len(models["big"].calls) == 1
    assert runtime.llm.calls[0] == models["big"].calls[0]
    [(model, status, prompt, _)] = await usage_rows(engine, models)
    assert (model, status) == ("big", "complete")
    one_call = sum(len(m.content) for m in models["big"].calls[0]) // 4
    assert prompt == 2 * one_call


async def test_nothing_of_the_refusal_is_streamed(models) -> None:  # type: ignore[no-untyped-def]
    await switch(models)
    models["big"]._reply = lambda m: "Staff receive 25 days of annual leave. [1]"
    events = parse_sse((await ask(models, path="/answers/stream")).text)
    shown = "".join(data["text"] for name, data in events if name == "delta")
    assert shown.startswith("Staff receive") and "NO_ANSWER" not in shown


@pytest.mark.parametrize("refusal", ["NO_ANSWER", "**NO_ANSWER**", "`NO_ANSWER`."])
async def test_dressed_up_refusals_count_and_are_never_shown(models, runtime, refusal) -> None:  # type: ignore[no-untyped-def]
    await switch(models)
    runtime.llm._reply = lambda m: refusal
    events = parse_sse((await ask(models, path="/answers/stream")).text)
    shown = "".join(data["text"] for name, data in events if name == "delta")
    assert "NO_ANSWER" not in shown
    assert events[-1][1]["model"] == "big" and events[-1][1]["status"] == "complete"


async def test_an_answer_is_not_asked_twice(models, runtime) -> None:  # type: ignore[no-untyped-def]
    await switch(models)
    runtime.llm._reply = lambda m: "Staff receive 25 days. [1]"
    assert (await ask(models)).json()["model"] == "small"
    assert models["big"].calls == []


async def test_nothing_is_asked_when_search_found_nothing(models, runtime, client, engine) -> None:  # type: ignore[no-untyped-def]
    await switch(models)
    strict = client._transport.app.dependency_overrides[get_settings]().model_copy(
        update={"answer_min_similarity": 0.999}
    )
    client._transport.app.dependency_overrides[get_settings] = lambda: strict
    body = (await ask(models, "zorblat quixom vrenna")).json()
    assert body["status"] == "abstained"
    assert [r[0] for r in await usage_rows(engine, models)] == ["none"]
    assert runtime.llm.calls == [] and models["big"].calls == []


async def test_both_refusing_is_an_abstention(models, engine) -> None:  # type: ignore[no-untyped-def]
    await switch(models)
    models["big"]._reply = lambda m: "NO_ANSWER"
    body = (await ask(models)).json()
    assert body["status"] == "abstained" and body["text"] == ABSTAIN_TEXT
    assert [r[0] for r in await usage_rows(engine, models)] == ["big"]


async def test_a_failing_second_model_leaves_the_first_answer(models, engine) -> None:  # type: ignore[no-untyped-def]
    await switch(models)
    models["big"]._fail_after = 0
    body = (await ask(models)).json()
    assert body["status"] == "abstained" and body["model"] == "small"
    [(model, status, prompt, _)] = await usage_rows(engine, models)
    assert (model, status) == ("small", "abstained") and prompt > 0


async def test_access_lost_between_the_two_calls(models, runtime, engine) -> None:  # type: ignore[no-untyped-def]
    """The passages must not reach the second model once the asker is out."""
    await switch(models)
    emma, tenant = await models["emma"].user_id(), models["tenant"]

    class Leaving(FakeLLM):
        async def stream(self, messages, tools=()):  # type: ignore[no-untyped-def]
            r = await models["alice"].call("DELETE", f"/members/{emma}", tenant)
            assert r.status_code < 300, r.text
            async for item in super().stream(messages, tools):
                yield item

    runtime.llm = Leaving(reply=lambda m: "NO_ANSWER", model="small")
    body = (await ask(models, who="emma")).json()
    assert body["withheld"] is True and models["big"].calls == []


@pytest.mark.parametrize("how", ["fails", "says nothing"])
async def test_a_second_model_that_gives_nothing_leaves_the_refusal_and_is_counted(  # type: ignore[no-untyped-def]
    models, runtime, engine, monkeypatch, how
) -> None:
    await switch(models)
    broken = FakeLLM(reply=lambda m: "" if how == "says nothing" else "Staff receive", model="big")
    if how == "fails":
        broken = FakeLLM(reply=lambda m: "Staff receive 25 days.", fail_after=0, model="big")
    monkeypatch.setattr(runtime, "llm_for", lambda name: broken if name == "big" else runtime.llm)
    body = (await ask(models)).json()
    assert body["status"] == "abstained" and body["model"] == "small"
    assert body["text"] == ABSTAIN_TEXT
    [(model, _, prompt, _)] = await usage_rows(engine, models)
    one_call = len("".join(m.content for m in runtime.llm.calls[0])) // 4
    assert model == "small" and prompt > one_call  # the second call's prompt is counted too
