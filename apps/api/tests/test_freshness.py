"""Review dates and replaced documents.

A replacement only changes things for people who can read the newer document. For everyone else
nothing may differ, or they would learn that it exists.
"""

import uuid
from datetime import date, timedelta

import pytest

from atlas.ingestion.pipeline import relay_outbox
from atlas.rag.history import OUTDATED
from helpers import make_workspace
from test_answers import doc_ready, org  # noqa: F401  (the fixture)
from test_scope import collection, titles

OLD = b"# Leave\n\nStaff receive 20 days of annual leave.\n"
NEW = b"# Leave\n\nStaff receive 24 days of annual leave.\n"
QUESTION = "annual leave"


@pytest.fixture
async def pair(engine, runtime, org):  # type: ignore[no-untyped-def]  # noqa: F811
    """An old policy emma can read, and a newer one she can't."""
    old = await doc_ready(
        engine, runtime, org, data=OLD, title="Leave 2025", share_with=org["emma"]
    )
    new = await doc_ready(engine, runtime, org, data=NEW, title="Leave 2026")
    org["old"], org["new"] = old["document_id"], new["document_id"]
    return org


async def freshness(o, document, body, who="kim"):  # type: ignore[no-untyped-def]
    return await o[who].call("PATCH", f"/documents/{document}/freshness", o["tenant"], json=body)


async def replace(o) -> None:  # type: ignore[no-untyped-def]
    r = await freshness(o, o["old"], {"replaced_by": o["new"]})
    assert r.status_code == 200, r.text


async def document(o, who, document_id):  # type: ignore[no-untyped-def]
    r = await o[who].call("GET", f"/documents/{document_id}", o["tenant"])
    assert r.status_code == 200, r.text
    return r.json()


async def share(o, document_id, who, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    r = await o["kim"].call(
        "PUT",
        f"/documents/{document_id}/acl",
        o["tenant"],
        json={
            "grants": [
                {
                    "principal_type": "user",
                    "principal_id": await o[who].user_id(),
                    "permission": "read",
                }
            ]
        },
    )
    assert r.status_code == 200, r.text
    await relay_outbox(engine, runtime)  # let the search index learn who can read it


async def test_a_reader_of_the_newer_document_no_longer_gets_the_older(pair) -> None:  # type: ignore[no-untyped-def]
    assert await titles(pair, "kim", None) == ["Leave 2025", "Leave 2026"]
    await replace(pair)
    assert await titles(pair, "kim", None) == ["Leave 2026"]
    assert (await document(pair, "kim", pair["old"]))["replaced_by"] == {
        "id": pair["new"],
        "title": "Leave 2026",
    }


async def test_someone_who_cannot_read_the_newer_one_sees_no_change(pair, engine, runtime) -> None:  # type: ignore[no-untyped-def]
    async def seen():  # type: ignore[no-untyped-def]
        listed = await pair["emma"].call("GET", "/documents", pair["tenant"])
        return (
            await titles(pair, "emma", None),
            listed.json(),
            await document(pair, "emma", pair["old"]),
        )

    before = await seen()
    await replace(pair)
    assert await seen() == before
    assert before[2]["replaced_by"] is None
    # Once she can read the newer one, she gets that instead.
    await share(pair, pair["new"], "emma", engine, runtime)
    assert await titles(pair, "emma", None) == ["Leave 2026"]


async def test_picking_the_old_document_by_itself_still_searches_it(pair) -> None:  # type: ignore[no-untyped-def]
    await replace(pair)
    both = await collection(pair, "Leave", [pair["old"], pair["new"]])
    assert await titles(pair, "kim", {"collection_ids": [both]}) == ["Leave 2026"]
    assert await titles(pair, "kim", {"document_id": pair["old"]}) == ["Leave 2025"]


async def test_deleting_the_replacement_brings_the_old_one_back(pair) -> None:  # type: ignore[no-untyped-def]
    await replace(pair)
    r = await pair["kim"].call("DELETE", f"/documents/{pair['new']}", pair["tenant"])
    assert r.status_code == 204
    assert await titles(pair, "kim", None) == ["Leave 2025"]
    assert (await document(pair, "kim", pair["old"]))["replaced_by"] is None


async def test_a_replacement_still_being_processed_changes_nothing(pair) -> None:  # type: ignore[no-untyped-def]
    made = await pair["kim"].call("POST", "/documents", pair["tenant"], json={"title": "Empty"})
    r = await freshness(pair, pair["old"], {"replaced_by": made.json()["id"]})
    assert r.status_code == 200, r.text
    assert await titles(pair, "kim", None) == ["Leave 2025", "Leave 2026"]


async def test_the_replacement_has_to_be_newer_and_readable(pair) -> None:  # type: ignore[no-untyped-def]
    r = await freshness(pair, pair["new"], {"replaced_by": pair["old"]})
    assert r.status_code == 422 and r.json()["code"] == "not_newer"
    assert (await freshness(pair, pair["old"], {"replaced_by": pair["old"]})).status_code == 422
    missing = await freshness(pair, pair["old"], {"replaced_by": str(uuid.uuid4())})
    assert missing.status_code == 404


async def test_only_someone_who_manages_the_document_can_set_these(pair) -> None:  # type: ignore[no-untyped-def]
    for who, expected in (("emma", 403), ("alice", 404)):
        r = await freshness(pair, pair["old"], {"review_by": "2027-01-01"}, who)
        assert r.status_code == expected, who


async def test_a_field_left_out_stays_and_null_clears(pair) -> None:  # type: ignore[no-untyped-def]
    past = (date.today() - timedelta(days=2)).isoformat()
    await replace(pair)
    r = await freshness(pair, pair["old"], {"review_by": past})
    assert r.json()["review_overdue"] is True and r.json()["replaced_by"] is not None
    r = await freshness(pair, pair["old"], {"replaced_by": None})
    assert r.json()["replaced_by"] is None and r.json()["review_by"] == past
    hits = await pair["kim"].call("POST", "/search", pair["tenant"], json={"query": QUESTION})
    overdue = {h["document_title"]: h["review_overdue"] for h in hits.json()["hits"]}
    assert overdue == {"Leave 2025": True, "Leave 2026": False}


async def test_a_follow_up_does_not_repeat_an_answer_from_a_replaced_document(
    pair, runtime
) -> None:  # type: ignore[no-untyped-def]
    ask = {"question": "How many days of annual leave?", "scope": {"document_id": pair["old"]}}
    first = await pair["kim"].call("POST", "/answers", pair["tenant"], json=ask)
    assert first.status_code == 200, first.text
    await replace(pair)
    r = await pair["kim"].call(
        "POST",
        "/answers",
        pair["tenant"],
        json={"question": "And how many days?", "conversation_id": first.json()["conversation_id"]},
    )
    assert r.status_code == 200, r.text
    said = [m.content for m in runtime.llm.calls[-1]]
    assert OUTDATED in said and not any("20 days" in m for m in said[:-1])
    assert [s["title"] for s in r.json()["sources"]] == ["Leave 2026"]


async def test_another_workspace_is_refused(pair, actor) -> None:  # type: ignore[no-untyped-def]
    zoe = actor("zoe")
    other = await make_workspace(zoe, "Other")
    r = await zoe.call(
        "PATCH", f"/documents/{pair['old']}/freshness", other, json={"review_by": "2027-01-01"}
    )
    assert r.status_code == 404
