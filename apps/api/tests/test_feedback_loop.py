"""Unanswered questions, shared reports and test cases: what leaves a private conversation, who
sees it, and what takes it away again."""

# ruff: noqa: F811

import json
from datetime import UTC, datetime, timedelta

import pytest

from atlas.evaluation import live_run
from atlas.rag import gaps
from atlas.rag.llm import FakeLLM
from atlas.rag.prompt import ABSTAIN_TEXT
from helpers import add_member, make_workspace
from test_answers import doc_ready, org, parse_sse  # noqa: F401  (org is a fixture)
from test_ingestion_api import ingest

QUESTION = "How many days of annual leave do staff in India get?"
UNKNOWN = "What is the airspeed velocity of an unladen swallow?"
INDIA = b"# Leave\n\nStaff in India receive 24 days of annual leave.\n"


@pytest.fixture
async def shop(engine, runtime, org, actor):  # type: ignore[no-untyped-def]
    """A policy kim owns and emma can read, with a second curator who can't read it."""
    doc = await doc_ready(
        engine, runtime, org, data=INDIA, title="India leave", share_with=org["emma"]
    )
    paul = actor("paul")
    await add_member(org["alice"], org["tenant"], paul, "paul@example.test", "knowledge_manager")
    return {**org, "doc": doc["document_id"], "paul": paul}


async def collect(o, on=True):  # type: ignore[no-untyped-def]
    body = {"answers_per_user_hour": 100, "answers_per_tenant_day": 1000, "collect_gaps": on}
    r = await o["alice"].call("PUT", "/admin/settings", o["tenant"], json=body)
    assert r.status_code == 200, r.text
    assert r.json()["collect_gaps"] is on


async def ask(o, who="emma", question=QUESTION, **extra):  # type: ignore[no-untyped-def]
    r = await o[who].call("POST", "/answers", o["tenant"], json={"question": question, **extra})
    assert r.status_code == 200, r.text
    return r.json()


async def listed(o, path, who="kim"):  # type: ignore[no-untyped-def]
    r = await o[who].call("GET", path, o["tenant"])
    assert r.status_code == 200, r.text
    return r.json()


async def rate(o, message_id, who="emma", rating=-1, share=True):  # type: ignore[no-untyped-def]
    body = {"rating": rating, "share": share}
    r = await o[who].call("PUT", f"/messages/{message_id}/feedback", o["tenant"], json=body)
    assert r.status_code == 204, r.text


async def make_case(o, who="kim", **body):  # type: ignore[no-untyped-def]
    return await o[who].call("POST", "/test-cases", o["tenant"], json=body)


async def test_nothing_is_kept_until_an_admin_turns_it_on_and_the_page_said_so(shop) -> None:  # type: ignore[no-untyped-def]
    assert (await listed(shop, "/answers/options", "emma"))["collect_gaps"] is False
    assert (await ask(shop, question=UNKNOWN, gap_notice=True))["status"] == "abstained"
    await collect(shop)
    assert (await listed(shop, "/answers/options", "emma"))["collect_gaps"] is True
    await ask(shop, question=UNKNOWN)  # a page that showed no notice
    assert await listed(shop, "/content-gaps") == []
    await ask(shop, question=UNKNOWN, gap_notice=True)
    (group,) = await listed(shop, "/content-gaps")
    assert group["question"] == UNKNOWN
    # A question, a day and an id of its own: nothing that says who or when in the day.
    assert set(group["items"][0]) == {"id", "question", "day"}


async def test_only_a_first_unscoped_question_that_found_nothing_is_kept(shop, runtime) -> None:  # type: ignore[no-untyped-def]
    await collect(shop)
    answered = await ask(shop, gap_notice=True)
    assert answered["status"] == "complete"
    await ask(
        shop,
        question=UNKNOWN,
        gap_notice=True,
        conversation_id=answered["conversation_id"],
    )
    await ask(shop, question=UNKNOWN, gap_notice=True, scope={"document_id": shop["doc"]})
    assert await listed(shop, "/content-gaps") == []
    runtime.llm = FakeLLM(reply=lambda m: "NO_ANSWER")  # the model, not the search, gives up
    r = await shop["emma"].call(
        "POST",
        "/answers/stream",
        shop["tenant"],
        json={"question": QUESTION, "gap_notice": True},
    )
    assert parse_sse(r.text)[-1][1]["status"] == "abstained"
    (group,) = await listed(shop, "/content-gaps")
    assert group["question"] == QUESTION


async def test_similar_questions_group_and_a_curator_can_delete_one(shop) -> None:  # type: ignore[no-untyped-def]
    await collect(shop)
    for q in (UNKNOWN, UNKNOWN.upper(), "Which parking space belongs to the finance team?"):
        await ask(shop, question=q, gap_notice=True)
    groups = await listed(shop, "/content-gaps")
    assert [len(g["items"]) for g in groups] == [2, 1]
    gone = groups[1]["items"][0]["id"]
    r = await shop["emma"].call("DELETE", f"/content-gaps/{gone}", shop["tenant"])
    assert r.status_code == 403
    r = await shop["kim"].call("DELETE", f"/content-gaps/{gone}", shop["tenant"])
    assert r.status_code == 204
    assert len(await listed(shop, "/content-gaps")) == 1


async def test_questions_expire_after_ninety_days(shop, engine) -> None:  # type: ignore[no-untyped-def]
    await collect(shop)
    await ask(shop, question=UNKNOWN, gap_notice=True)
    now = datetime.now(UTC)
    assert await gaps.prune(engine, now=now + timedelta(days=gaps.KEPT_DAYS - 1)) == 0
    assert await gaps.prune(engine, now=now + timedelta(days=gaps.KEPT_DAYS + 1)) == 1
    assert await listed(shop, "/content-gaps") == []


@pytest.mark.parametrize("who", ["emma", "audrey"])
async def test_only_curators_see_any_of_it(shop, actor, who) -> None:  # type: ignore[no-untyped-def]
    if who == "audrey":
        shop["audrey"] = actor("audrey")
        await add_member(
            shop["alice"], shop["tenant"], shop["audrey"], "audrey@example.test", "auditor"
        )
    for path in ("/content-gaps", "/feedback-reports", "/test-cases", "/test-cases/export"):
        r = await shop[who].call("GET", path, shop["tenant"])
        assert r.status_code == 403, path
    r = await make_case(shop, who, question="q", should_abstain=True)
    assert r.status_code == 403


async def test_another_workspace_sees_none_of_it(shop) -> None:  # type: ignore[no-untyped-def]
    await collect(shop)
    await ask(shop, question=UNKNOWN, gap_notice=True)
    await rate(shop, (await ask(shop))["message_id"])
    assert (await make_case(shop, question="q", should_abstain=True)).status_code == 201
    other = await make_workspace(shop["kim"], "Other")
    for path in ("/content-gaps", "/feedback-reports", "/test-cases"):
        r = await shop["kim"].call("GET", path, other)
        assert r.status_code == 200 and r.json() == [], path


async def test_a_report_is_a_copy_the_person_chose_to_make(shop) -> None:  # type: ignore[no-untyped-def]
    answer = await ask(shop)
    await rate(shop, answer["message_id"], share=False)
    assert await listed(shop, "/feedback-reports") == []
    await rate(shop, answer["message_id"])
    (report,) = await listed(shop, "/feedback-reports")
    assert report["question"] == QUESTION and report["answer"] == answer["text"]
    assert report["sources"][0]["title"] == "India leave"
    assert "24 days" in report["sources"][0]["passage"]
    body = json.dumps(report)
    assert "emma" not in body and answer["message_id"] not in body
    assert answer["conversation_id"] not in body

    # The rating list an admin sees gains nothing from it.
    ratings = (await shop["alice"].call("GET", "/admin/feedback", shop["tenant"])).text
    assert QUESTION not in ratings and report["id"] not in ratings


async def test_a_curator_who_cannot_read_a_source_sees_only_the_question(shop) -> None:  # type: ignore[no-untyped-def]
    await rate(shop, (await ask(shop))["message_id"])
    (report,) = await listed(shop, "/feedback-reports", "paul")
    assert report["question"] == QUESTION
    assert report["answer"] is None and report["sources"] == []
    assert "24 days" not in json.dumps(report)


async def test_an_abstention_report_shows_the_fixed_sentence_and_nothing_else(shop) -> None:  # type: ignore[no-untyped-def]
    await rate(shop, (await ask(shop, question=UNKNOWN))["message_id"])
    (report,) = await listed(shop, "/feedback-reports", "paul")
    assert report["answer"] == ABSTAIN_TEXT and report["sources"] == []


@pytest.mark.parametrize("way", ["unticked", "thumbs up", "rating removed", "conversation gone"])
async def test_a_report_goes_when_its_author_takes_it_back(shop, way) -> None:  # type: ignore[no-untyped-def]
    answer = await ask(shop)
    await rate(shop, answer["message_id"])
    (report,) = await listed(shop, "/feedback-reports")
    untouched = await make_case(shop, question=QUESTION, expected="24 days", report_id=report["id"])
    reworded = await make_case(
        shop, question="Annual leave in India?", expected="24 days", report_id=report["id"]
    )
    assert untouched.json()["linked"] is True and reworded.json()["linked"] is False
    if way == "unticked":
        await rate(shop, answer["message_id"], share=False)
    elif way == "thumbs up":
        await rate(shop, answer["message_id"], rating=1, share=True)
    elif way == "rating removed":
        path = f"/messages/{answer['message_id']}/feedback"
        assert (await shop["emma"].call("DELETE", path, shop["tenant"])).status_code == 204
    else:
        path = f"/conversations/{answer['conversation_id']}"
        assert (await shop["emma"].call("DELETE", path, shop["tenant"])).status_code == 204
    assert await listed(shop, "/feedback-reports") == []
    assert [c["id"] for c in await listed(shop, "/test-cases")] == [reworded.json()["id"]]


async def test_nobody_else_can_take_a_report_back(shop) -> None:  # type: ignore[no-untyped-def]
    answer = await ask(shop)
    await rate(shop, answer["message_id"])
    path = f"/messages/{answer['message_id']}/feedback"
    for who in ("kim", "alice"):
        await shop[who].call("DELETE", path, shop["tenant"])
    assert len(await listed(shop, "/feedback-reports")) == 1


async def test_deleting_a_document_removes_the_copies_and_the_cases(shop) -> None:  # type: ignore[no-untyped-def]
    await rate(shop, (await ask(shop))["message_id"])
    cited = await make_case(shop, question=QUESTION, expected="24", document_ids=[shop["doc"]])
    plain = await make_case(shop, question=UNKNOWN, should_abstain=True)
    assert cited.status_code == plain.status_code == 201
    r = await shop["kim"].call("DELETE", f"/documents/{shop['doc']}", shop["tenant"])
    assert r.status_code == 204
    assert await listed(shop, "/feedback-reports") == []
    assert [c["id"] for c in await listed(shop, "/test-cases")] == [plain.json()["id"]]


async def test_a_case_stays_within_what_the_curator_can_read(shop) -> None:  # type: ignore[no-untyped-def]
    r = await make_case(shop, "paul", question="q", expected="24", document_ids=[shop["doc"]])
    assert r.status_code == 404
    made = await make_case(shop, question="q", expected="24", document_ids=[shop["doc"]])
    assert made.json()["documents"] == [{"id": shop["doc"], "title": "India leave"}]
    assert await listed(shop, "/test-cases", "paul") == []
    path = f"/test-cases/{made.json()['id']}"
    assert (await shop["paul"].call("DELETE", path, shop["tenant"])).status_code == 404
    export = await shop["paul"].call("GET", "/test-cases/export", shop["tenant"])
    assert export.text == ""
    export = await shop["kim"].call("GET", "/test-cases/export", shop["tenant"])
    (line,) = export.text.splitlines()
    case = json.loads(line)
    assert case["must_include"] == ["24"] and case["must_cite"] == [shop["doc"]]
    assert case["turns"] == ["q"] and case["should_abstain"] is False


async def test_a_phrase_needs_a_document_to_protect_it(shop) -> None:  # type: ignore[no-untyped-def]
    r = await make_case(shop, question="q", expected="24 days")
    assert r.status_code == 422 and r.json()["code"] == "documents_required"


async def test_a_case_from_a_report_is_protected_by_everything_behind_it(shop) -> None:  # type: ignore[no-untyped-def]
    await rate(shop, (await ask(shop))["message_id"])
    (report,) = await listed(shop, "/feedback-reports")
    # Reworded, and no document ticked: the phrase may still come from the passages.
    made = await make_case(
        shop, question="Leave in India?", expected="24 days", report_id=report["id"]
    )
    assert made.status_code == 201 and made.json()["documents"] == []
    assert await listed(shop, "/test-cases", "paul") == []
    export = await shop["paul"].call("GET", "/test-cases/export", shop["tenant"])
    assert "24 days" not in export.text
    await shop["kim"].call("DELETE", f"/documents/{shop['doc']}", shop["tenant"])
    assert await listed(shop, "/test-cases") == []


async def test_a_passage_the_document_no_longer_holds_is_not_shown(shop, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    await rate(shop, (await ask(shop))["message_id"])
    r = await shop["kim"].call(
        "POST",
        f"/documents/{shop['doc']}/versions",
        shop["tenant"],
        files={"file": ("leave.md", b"# Leave\n\nSee the handbook.\n", "text/markdown")},
    )
    assert await ingest(engine, runtime, shop["tenant"], r.json()) == "succeeded"
    (report,) = await listed(shop, "/feedback-reports")
    assert [s["passage"] for s in report["sources"]] == [None]


@pytest.mark.parametrize("how", ["removed", "made an auditor"])
async def test_a_person_who_cannot_take_a_copy_back_has_it_removed(shop, how) -> None:  # type: ignore[no-untyped-def]
    await rate(shop, (await ask(shop))["message_id"])
    emma = await shop["emma"].user_id()
    if how == "removed":
        r = await shop["alice"].call("DELETE", f"/members/{emma}", shop["tenant"])
    else:
        r = await shop["alice"].call(
            "PATCH", f"/members/{emma}", shop["tenant"], json={"role": "auditor"}
        )
    assert r.status_code < 300, r.text
    assert await listed(shop, "/feedback-reports") == []


async def test_turning_collection_off_stops_questions_already_being_answered(shop, runtime) -> None:  # type: ignore[no-untyped-def]
    await collect(shop)

    class SlowModel(FakeLLM):
        async def stream(self, messages, tools=()):  # type: ignore[no-untyped-def]
            await collect(shop, False)
            async for item in super().stream(messages, tools):
                yield item

    runtime.llm = SlowModel(reply=lambda m: "NO_ANSWER")
    assert (await ask(shop, gap_notice=True))["status"] == "abstained"
    assert await listed(shop, "/content-gaps") == []


async def test_a_case_that_gets_no_answer_fails_alone_and_leaves_no_conversation(  # type: ignore[no-untyped-def]
    shop, client, runtime
) -> None:
    await make_case(shop, question=QUESTION, expected="24", document_ids=[shop["doc"]])
    await make_case(shop, question=UNKNOWN, should_abstain=True)
    export = await shop["kim"].call("GET", "/test-cases/export", shop["tenant"])
    cases = [json.loads(line) for line in export.text.splitlines()]
    before = (await listed(shop, "/conversations"))["items"]
    client.headers.update(shop["kim"].headers(shop["tenant"]))
    runtime.llm = FakeLLM(fail_after=0)  # the unknown question never reaches the model
    written: list[str] = []
    rows = await live_run.run(
        client, cases, prefix="/api/v1", record=lambda row: written.append(row["id"])
    )
    assert sorted(r["passed"] for r in rows) == [False, True]
    assert written == [c["id"] for c in cases]
    assert (await listed(shop, "/conversations"))["items"] == before


async def test_a_case_says_what_passing_means(shop) -> None:  # type: ignore[no-untyped-def]
    for bad in (
        {"question": "q"},
        {"question": "q", "should_abstain": True, "expected": "x"},
        {"question": "q", "should_abstain": True, "document_ids": [shop["doc"]]},
    ):
        assert (await make_case(shop, **bad)).status_code == 422, bad


async def test_exports_and_cases_are_audited_without_text(shop) -> None:  # type: ignore[no-untyped-def]
    await make_case(shop, question="secret question", should_abstain=True)
    await shop["kim"].call("GET", "/test-cases/export", shop["tenant"])
    events = (await shop["alice"].call("GET", "/admin/audit-events", shop["tenant"])).text
    assert "test_case.create" in events and "test_case.export" in events
    assert "secret question" not in events


async def test_exported_cases_run_and_upload_no_text(shop, client) -> None:  # type: ignore[no-untyped-def]
    await collect(shop)
    await make_case(shop, question=QUESTION, expected="24", document_ids=[shop["doc"]])
    await make_case(shop, question=UNKNOWN, should_abstain=True)
    export = await shop["kim"].call("GET", "/test-cases/export", shop["tenant"])
    cases = [json.loads(line) for line in export.text.splitlines()]
    before = (await listed(shop, "/conversations"))["items"]
    client.headers.update(shop["kim"].headers(shop["tenant"]))
    rows = await live_run.run(client, cases, prefix="/api/v1")
    assert [r["passed"] for r in rows] == [True, True], rows
    # Nothing is left behind: no conversation, and nothing collected.
    assert (await listed(shop, "/conversations"))["items"] == before
    assert await listed(shop, "/content-gaps") == []
    body = live_run.upload_body(rows, cases, "abc")
    r = await shop["kim"].call("POST", "/admin/eval-runs", shop["tenant"], json=body)
    assert r.status_code == 201, r.text
    saved = await shop["kim"].call("GET", f"/admin/eval-runs/{r.json()['id']}", shop["tenant"])
    for private in (QUESTION, UNKNOWN, "24 days", "India"):
        assert private not in saved.text, private
    assert saved.json()["summary"]["report"]["pass_rate"] == 1.0
