"""Limits, usage records, feedback, settings and stored evaluation runs."""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from atlas.config import get_settings
from atlas.db.session import request_session
from atlas.rag.llm import FakeLLM
from helpers import add_member, make_workspace
from test_answers import QUESTION, ask, doc_ready


@pytest.fixture(autouse=True)
def _reset(runtime):  # type: ignore[no-untyped-def]
    runtime.llm = FakeLLM()
    settings = get_settings()
    original = settings.answer_min_similarity
    settings.answer_min_similarity = 0.55  # the test embedder scores lower than the real one
    yield
    settings.answer_min_similarity = original


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma, audrey = actor("alice"), actor("kim"), actor("emma"), actor("audrey")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, audrey, "audrey@example.test", "auditor")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma, "audrey": audrey}


async def set_limits(org, hour=60, day=2000, model=None):  # type: ignore[no-untyped-def]
    resp = await org["alice"].call(
        "PUT",
        "/admin/settings",
        org["tenant"],
        json={"answers_per_user_hour": hour, "answers_per_tenant_day": day, "answer_model": model},
    )
    assert resp.status_code == 200, resp.text


# ---- limits ----------------------------------------------------------------------------------


async def test_the_hourly_limit_refuses_with_retry_after_and_leaves_nothing_behind(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    await set_limits(org, hour=2)
    for _ in range(2):
        assert (await ask(org["emma"], t)).status_code == 200
    refused = await ask(org["emma"], t)
    assert refused.status_code == 429
    assert refused.json()["code"] == "rate_limited"
    assert 1 <= int(refused.headers["retry-after"]) <= 3600
    listed = (await org["emma"].call("GET", "/conversations", t)).json()
    assert len(listed["items"]) == 2  # the refused question created no conversation
    stream = await org["emma"].call("POST", "/answers/stream", t, json={"question": QUESTION})
    assert stream.status_code == 429  # refused before any streaming starts
    # Someone else is not affected by emma's limit.
    await doc_ready(engine, runtime, org)
    assert (await ask(org["kim"], t)).status_code == 200


async def test_simultaneous_questions_cannot_slip_past_the_limit(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    await set_limits(org, hour=2)
    results = await asyncio.gather(*(ask(org["emma"], t) for _ in range(6)))
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 200, 429, 429, 429, 429]


async def test_the_workspace_daily_budget_stops_everyone(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    await set_limits(org, day=1)
    assert (await ask(org["emma"], t)).status_code == 200
    refused = await ask(org["kim"], t)
    assert refused.status_code == 429 and "daily" in refused.json()["detail"]


async def test_limits_can_only_be_changed_by_an_admin_and_are_audited(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = {"answers_per_user_hour": 5, "answers_per_tenant_day": 50, "answer_model": None}
    for who in ("kim", "emma", "audrey"):
        assert (await org[who].call("PUT", "/admin/settings", t, json=body)).status_code == 403
        assert (await org[who].call("GET", "/admin/settings", t)).status_code == 403
    assert (await org["alice"].call("PUT", "/admin/settings", t, json=body)).status_code == 200
    got = (await org["alice"].call("GET", "/admin/settings", t)).json()
    assert got["answers_per_user_hour"] == 5 and got["default_model"]
    assert "key" not in json.dumps(got).replace("key_configured", "").replace("allow_api_keys", "")
    assert "api_key" not in got and "provider_host" in got
    bad = await org["alice"].call(
        "PUT", "/admin/settings", t, json={**body, "answer_model": "not-on-the-list"}
    )
    assert bad.status_code == 422
    for value in (0, 20000):
        assert (
            await org["alice"].call(
                "PUT", "/admin/settings", t, json={**body, "answers_per_user_hour": value}
            )
        ).status_code == 422
    events = (
        await org["alice"].call("GET", "/admin/audit-events?action=settings.update", t)
    ).json()
    assert events["items"] and events["items"][0]["detail"]["after"]["answers_per_user_hour"] == 5


def test_a_workspace_can_only_pick_a_model_the_server_allows() -> None:
    from atlas.config import Settings
    from atlas.ingestion.runtime import Runtime
    from atlas.rag.llm import OpenAICompatLLM, make_llm

    settings = Settings(
        llm_provider="openai",
        llm_base_url="https://router.example/api/v1",
        llm_model="base/model",
        llm_allowed_models="other/model",
        llm_remote_api_key="secret-key",
    )
    rt = Runtime(store=None, index=None, embedder=None, dispatch=lambda *_: None)  # type: ignore[arg-type]
    rt.llm = make_llm(settings)
    rt.settings = settings
    assert rt.llm_for(None) is rt.llm and rt.llm_for("base/model") is rt.llm
    assert rt.llm_for("evil/model") is rt.llm  # not on the list, so the default is used
    chosen = rt.llm_for("other/model")
    assert isinstance(chosen, OpenAICompatLLM) and chosen.model == "other/model"
    assert chosen._base == rt.llm._base and chosen._key == rt.llm._key  # type: ignore[attr-defined]
    assert rt.llm_for("other/model") is chosen  # built once


# ---- usage -----------------------------------------------------------------------------------


async def test_usage_counts_every_attempt_and_holds_no_text(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    assert (await ask(org["emma"], t)).status_code == 200  # answered
    assert (
        await ask(org["emma"], t, "What is the airspeed of a laden swallow?")
    ).status_code == 200
    runtime.llm = FakeLLM(fail_after=3)
    assert (await ask(org["emma"], t)).status_code == 503  # the model fails midway
    shown = (await org["alice"].call("GET", "/admin/usage?days=7", t)).json()
    totals = shown["totals"]
    assert totals["questions"] == 3
    assert totals["answered"] == 1 and totals["abstained"] == 1 and totals["failed"] == 1
    assert totals["estimated"] >= 1  # the failed call reported no token counts
    assert totals["cost_usd"] == 0 and totals["unpriced"] == 0  # a local model costs nothing
    assert shown["by_user"][0]["email"].startswith("emma") and shown["by_user"][0]["questions"] == 3
    assert shown["by_day"] and shown["by_model"][0]["model"] == "fake-1"
    raw = json.dumps(shown).lower()
    assert "annual leave" not in raw and "swallow" not in raw  # no question or answer text
    # Auditors may look; employees and knowledge managers may not.
    assert (await org["audrey"].call("GET", "/admin/usage", t)).status_code == 200
    for who in ("emma", "kim"):
        assert (await org[who].call("GET", "/admin/usage", t)).status_code == 403


async def test_a_cancelled_answer_is_still_recorded(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(
        reply=lambda m: "Staff get 25 days of annual leave [1]. " * 8, chunk=4, delay=0.02
    )
    from atlas.auth.deps import RequestContext
    from atlas.rag.service import prepare_and_stream

    kim_id = uuid.UUID(await org["kim"].user_id())
    ctx = RequestContext(user_id=kim_id, tenant_id=t, role="knowledge_manager", request_id=None)
    prep, events = await prepare_and_stream(engine, runtime, get_settings(), ctx, QUESTION, None)
    async for ev in events:
        if ev["event"] == "delta":
            break
    await events.aclose()  # type: ignore[attr-defined]
    shown = (await org["alice"].call("GET", "/admin/usage", t)).json()
    assert shown["totals"]["questions"] == 1 and shown["totals"]["cancelled"] == 1
    assert shown["totals"]["completion_tokens"] > 0  # estimated from what was written
    assert shown["totals"]["estimated"] == 1


async def test_usage_is_per_workspace(engine, runtime, org, actor) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    await ask(org["kim"], t)
    outsider = actor("finn")
    other = await make_workspace(outsider, "Elsewhere")
    assert (await outsider.call("GET", "/admin/usage", other)).json()["totals"]["questions"] == 0
    assert (await outsider.call("GET", "/admin/usage", t)).status_code in (403, 404)


async def test_usage_rows_cannot_be_deleted_by_the_app(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    await ask(org["kim"], t)
    kim_id = uuid.UUID(await org["kim"].user_id())
    async with request_session(engine, user_id=kim_id, tenant_id=t) as db:
        with pytest.raises(Exception, match="permission denied"):
            await db.execute(text("DELETE FROM usage_events"))


# ---- feedback --------------------------------------------------------------------------------


async def rate(who, org, message_id, **body):  # type: ignore[no-untyped-def]
    return await who.call("PUT", f"/messages/{message_id}/feedback", org["tenant"], json=body)


async def test_people_rate_their_own_answers_and_admins_see_no_chat(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    answer = (await ask(org["emma"], t)).json()
    mid = answer["message_id"]
    assert (await rate(org["emma"], org, mid, rating=1)).status_code == 204
    detail = (
        await org["emma"].call("GET", f"/conversations/{answer['conversation_id']}", t)
    ).json()
    assert [m["feedback"] for m in detail["messages"] if m["role"] == "assistant"] == [1]
    # Change her mind: a thumbs down with a reason and a note.
    assert (
        await rate(org["emma"], org, mid, rating=-1, reason="wrong", comment="  Not what I asked\n")
    ).status_code == 204
    shown = (await org["alice"].call("GET", "/admin/feedback", t)).json()
    assert shown["summary"] == {
        "up": 0,
        "down": 1,
        "by_reason": {"wrong": 1},
        "by_model": {"fake-1": {"up": 0, "down": 1}},
    }
    item = shown["items"][0]
    assert item["comment"] == "Not what I asked" and item["reason"] == "wrong"
    raw = json.dumps(shown).lower()
    assert "annual leave" not in raw and "25 days" not in raw  # neither question nor answer
    assert set(item) == {
        "message_id",
        "rating",
        "reason",
        "comment",
        "model",
        "prompt_version",
        "created_at",
    }
    # Clearing removes it.
    assert (await org["emma"].call("DELETE", f"/messages/{mid}/feedback", t)).status_code == 204
    assert (await org["alice"].call("GET", "/admin/feedback", t)).json()["summary"]["down"] == 0


async def test_feedback_is_private_to_the_author_and_the_roles(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    await doc_ready(engine, runtime, org, share_with=org["emma"])
    mid = (await ask(org["emma"], t)).json()["message_id"]
    # Another person cannot rate (or even find) it, and an admin cannot rate it either.
    assert (await rate(org["kim"], org, mid, rating=1)).status_code == 404
    assert (await rate(org["alice"], org, mid, rating=1)).status_code == 404
    assert (await rate(org["emma"], org, mid, rating=1, reason="nope")).status_code == 422
    assert (await rate(org["emma"], org, mid, rating=0)).status_code == 422
    assert (await rate(org["emma"], org, mid, rating=1, comment="x" * 501)).status_code == 422
    assert (await rate(org["emma"], org, mid, rating=1)).status_code == 204
    # Employees and auditors cannot read the feedback list; admins and managers can.
    for who, code in (("emma", 403), ("audrey", 403), ("kim", 200), ("alice", 200)):
        assert (await org[who].call("GET", "/admin/feedback", t)).status_code == code
    # Row-level security: kim cannot change emma's rating even with SQL.
    kim_id = uuid.UUID(await org["kim"].user_id())
    async with request_session(engine, user_id=kim_id, tenant_id=t) as db:
        done = await db.execute(text("UPDATE message_feedback SET rating = -1"))
        assert done.rowcount == 0
        gone = await db.execute(text("DELETE FROM message_feedback"))
        assert gone.rowcount == 0


async def test_an_answer_you_can_no_longer_see_cannot_be_rated(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    doc = await doc_ready(engine, runtime, org, share_with=org["emma"])
    mid = (await ask(org["emma"], t)).json()["message_id"]
    await org["kim"].call("PUT", f"/documents/{doc['document_id']}/acl", t, json={"grants": []})
    assert (await rate(org["emma"], org, mid, rating=1)).status_code == 404


# ---- evaluation runs -------------------------------------------------------------------------

RUN = {
    "dataset": "v2",
    "label": "test run",
    "model": "fake-1",
    "prompt_version": "answer-2",
    "answer_min_similarity": 0.8,
    "git_commit": "abc1234",
    "summary": {"report": {"cases": 1, "pass_rate": 1.0}},
    "cases": [{"id": "c1", "passed": True, "status": "complete", "text": "ok"}],
}


async def test_evaluation_runs_are_stored_listed_and_compared(org, actor) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    made = await org["kim"].call("POST", "/admin/eval-runs", t, json=RUN)
    assert made.status_code == 201, made.text
    run_id = made.json()["id"]
    listed = (await org["alice"].call("GET", "/admin/eval-runs", t)).json()
    assert [r["id"] for r in listed] == [run_id] and "cases" not in listed[0]
    detail = (await org["alice"].call("GET", f"/admin/eval-runs/{run_id}", t)).json()
    assert detail["cases"][0]["id"] == "c1" and detail["summary"]["report"]["pass_rate"] == 1.0
    for who in ("emma", "audrey"):
        assert (await org[who].call("GET", "/admin/eval-runs", t)).status_code == 403
        assert (await org[who].call("POST", "/admin/eval-runs", t, json=RUN)).status_code == 403
    outsider = actor("finn")
    other = await make_workspace(outsider, "Elsewhere")
    assert (await outsider.call("GET", f"/admin/eval-runs/{run_id}", other)).status_code == 404
    assert (await outsider.call("GET", "/admin/eval-runs", other)).json() == []
    too_many = {**RUN, "cases": [{"id": str(i)} for i in range(501)]}
    assert (await org["kim"].call("POST", "/admin/eval-runs", t, json=too_many)).status_code == 422
    big = {**RUN, "cases": [{"id": "x", "text": "y" * 600_000} for _ in range(4)]}
    assert (await org["kim"].call("POST", "/admin/eval-runs", t, json=big)).status_code == 413
    assert (await org["kim"].call("DELETE", f"/admin/eval-runs/{run_id}", t)).status_code == 204
    assert (await org["alice"].call("GET", f"/admin/eval-runs/{run_id}", t)).status_code == 404
    actions = {
        e["action"]
        for e in (await org["alice"].call("GET", "/admin/audit-events", t)).json()["items"]
    }
    assert {"eval_run.create", "eval_run.delete"} <= actions


def test_cost_comes_from_the_provider_then_the_price_table() -> None:
    from atlas.rag.llm import Usage
    from atlas.usage import Pricing, cost_of

    hosted = Pricing(provider="openai", per_million={"m": (1.0, 2.0)})
    assert cost_of(hosted, "m", Usage(1000, 500, 0.5)) == (0.5, "provider")
    cost, source = cost_of(hosted, "m", Usage(1_000_000, 1_000_000))
    assert (round(cost or 0, 6), source) == (3.0, "price_table")
    assert cost_of(hosted, "other", Usage(10, 10)) == (None, "unknown")
    assert cost_of(hosted, "m", Usage(None, None)) == (None, "unknown")
    assert cost_of(hosted, "none", Usage(0, 0)) == (0.0, "local")  # answered without a model
    assert cost_of(Pricing(provider="ollama"), "qwen", Usage(5, 5)) == (0.0, "local")


def test_the_wait_is_written_for_people() -> None:
    from atlas.usage import _wait_words, rate_limited

    assert _wait_words(40) == "40 seconds"
    assert _wait_words(3359) == "about 56 minutes"
    assert _wait_words(7200) == "about 2 hours"
    assert (
        "1 question an hour" not in rate_limited(5, "x").detail
    )  # the wording comes from the caller


async def test_old_usage_rows_are_pruned_and_recent_ones_stay(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    from datetime import UTC, datetime, timedelta

    from atlas.usage import prune

    t = org["tenant"]
    await doc_ready(engine, runtime, org)
    await ask(org["kim"], t)
    await ask(org["kim"], t)
    kim_id = uuid.UUID(await org["kim"].user_id())

    async def count() -> int:
        async with request_session(engine, user_id=kim_id, tenant_id=t) as db:
            return int((await db.execute(text("SELECT count(*) FROM usage_events"))).scalar_one())

    assert await count() == 2
    assert await prune(engine, 0) == 0  # zero days means keep everything
    assert await prune(engine, 400) == 0  # nothing is that old yet
    assert await count() == 2
    later = datetime.now(UTC) + timedelta(days=500)
    assert await prune(engine, 400, now=later) == 2
    assert await count() == 0
