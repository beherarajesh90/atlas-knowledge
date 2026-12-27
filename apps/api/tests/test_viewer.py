"""What the source viewer asks for: the original file, and more about a cited passage.

The file route is the first way an original leaves Atlas, so most of this is about who is refused.
"""

import uuid

import pytest
from sqlalchemy import text

from atlas.db.session import request_session
from helpers import add_member, make_workspace
from test_ingestion_api import ingest, upload
from test_parsing import minimal_pdf

LEAVE = (
    b"# Leave\n\nFull-time staff receive 25 days of annual leave.\n\n"
    b"# Expenses\n\nSubmit receipts within 30 days.\n"
)


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma, audrey, eve = (actor(n) for n in ("alice", "kim", "emma", "audrey", "eve"))
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    await add_member(alice, tenant, audrey, "audrey@example.test", "auditor")
    other = await make_workspace(eve, "Other")
    return {
        "tenant": tenant,
        "other": other,
        "alice": alice,
        "kim": kim,
        "emma": emma,
        "audrey": audrey,
        "eve": eve,
    }


async def ready(engine, runtime, org, name="leave.md", data=LEAVE):  # type: ignore[no-untyped-def]
    body = (await upload(org["kim"], org["tenant"], name, data)).json()
    assert await ingest(engine, runtime, org["tenant"], body) == "succeeded"
    return body


async def grant_emma(org, doc) -> None:  # type: ignore[no-untyped-def]
    resp = await org["kim"].call(
        "PUT",
        f"/documents/{doc}/acl",
        org["tenant"],
        json={
            "grants": [
                {
                    "principal_type": "user",
                    "principal_id": await org["emma"].user_id(),
                    "permission": "read",
                }
            ]
        },
    )
    assert resp.status_code == 200, resp.text


async def revoke_all(org, doc) -> None:  # type: ignore[no-untyped-def]
    resp = await org["kim"].call("PUT", f"/documents/{doc}/acl", org["tenant"], json={"grants": []})
    assert resp.status_code == 200, resp.text


async def fetch(who, tenant, body, version=None):  # type: ignore[no-untyped-def]
    return await who.call(
        "GET",
        f"/documents/{body['document_id']}/file",
        tenant,
        params={"version": str(version or body["version_id"])},
    )


async def audit_rows(engine, org, action):  # type: ignore[no-untyped-def]
    user = uuid.UUID(await org["alice"].user_id())
    async with request_session(engine, user_id=user, tenant_id=org["tenant"]) as db:
        return (
            await db.execute(
                text(
                    "SELECT actor_id, resource_id, detail FROM audit_events WHERE action = :a"
                    " ORDER BY created_at"
                ),
                {"a": action},
            )
        ).all()


# -- the original file --------------------------------------------------------------------------


async def test_the_owner_gets_the_original_bytes_as_a_download(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    resp = await fetch(org["kim"], org["tenant"], body)
    assert resp.status_code == 200, resp.text
    assert resp.content == LEAVE
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"].startswith('attachment; filename="leave.md"')
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["cache-control"] == "no-store"


async def test_a_pdf_is_sent_as_a_pdf(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org, "leave.pdf", minimal_pdf("Annual leave is 25 days."))
    resp = await fetch(org["kim"], org["tenant"], body)
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-disposition"].startswith("attachment;")


async def test_html_is_never_sent_as_html(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    page = b"<html><body><h1>Leave</h1><p>25 days of leave.</p><script>x()</script></body></html>"
    body = await ready(engine, runtime, org, "leave.html", page)
    resp = await fetch(org["kim"], org["tenant"], body)
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"].startswith("attachment;")


async def test_a_name_in_another_language_survives_the_header(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org, 'congé "2026".md', LEAVE)
    header = (await fetch(org["kim"], org["tenant"], body)).headers["content-disposition"]
    assert "filename*=UTF-8''cong%C3%A9" in header
    assert header.count('"') == 2  # only the pair around the plain name


async def test_someone_granted_read_can_download(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    await grant_emma(org, body["document_id"])
    assert (await fetch(org["emma"], org["tenant"], body)).content == LEAVE


@pytest.mark.parametrize("who", ["emma", "alice", "audrey"])
async def test_without_access_the_file_does_not_exist(engine, runtime, org, who) -> None:  # type: ignore[no-untyped-def]
    """An employee with no grant, an admin with no grant and an auditor."""
    body = await ready(engine, runtime, org)
    resp = await fetch(org[who], org["tenant"], body)
    assert resp.status_code == 404 and resp.json()["code"] == "not_found"
    assert b"25 days" not in resp.content
    denied = await audit_rows(engine, org, "access.denied")
    assert [r[1] for r in denied] == [body["document_id"]]


async def test_another_workspace_cannot_reach_it(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    assert (await fetch(org["eve"], org["other"], body)).status_code == 404
    assert (await fetch(org["eve"], org["tenant"], body)).status_code in (403, 404)


async def test_access_removed_means_no_more_downloads(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    await grant_emma(org, body["document_id"])
    await revoke_all(org, body["document_id"])
    assert (await fetch(org["emma"], org["tenant"], body)).status_code == 404


async def test_access_removed_while_the_file_is_read_sends_nothing(  # type: ignore[no-untyped-def]
    engine, runtime, org
) -> None:
    body = await ready(engine, runtime, org)
    await grant_emma(org, body["document_id"])
    read = runtime.store.get

    async def read_then_revoke(key: str) -> bytes:
        data = await read(key)
        await revoke_all(org, body["document_id"])
        return data

    runtime.store.get = read_then_revoke  # type: ignore[method-assign]
    resp = await fetch(org["emma"], org["tenant"], body)
    assert resp.status_code == 404 and b"25 days" not in resp.content
    assert await audit_rows(engine, org, "document.open") == []


async def test_a_deleted_document_has_no_file(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    resp = await org["kim"].call("DELETE", f"/documents/{body['document_id']}", org["tenant"])
    assert resp.status_code == 204, resp.text
    assert (await fetch(org["kim"], org["tenant"], body)).status_code == 404


async def test_only_the_current_version_is_sent(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await ready(engine, runtime, org)
    files = {"file": ("leave.md", LEAVE.replace(b"25", b"28"), "text/markdown")}
    v2 = (
        await org["kim"].call("POST", f"/documents/{body['document_id']}/versions", t, files=files)
    ).json()
    assert (await fetch(org["kim"], t, body, v2["version_id"])).status_code == 404  # not ready
    await ingest(engine, runtime, t, v2)
    assert (await fetch(org["kim"], t, body)).status_code == 404  # replaced
    assert b"28 days" in (await fetch(org["kim"], t, body, v2["version_id"])).content


async def test_a_made_up_or_missing_version_is_refused(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    t = org["tenant"]
    assert (await fetch(org["kim"], t, body, uuid.uuid4())).status_code == 404
    resp = await org["kim"].call("GET", f"/documents/{body['document_id']}/file", t)
    assert resp.status_code == 422


async def test_a_version_of_another_document_is_refused(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    mine = await ready(engine, runtime, org)
    other = await ready(engine, runtime, org, "other.md", b"# Pay\n\nPay day is the 25th.\n")
    resp = await fetch(org["kim"], org["tenant"], mine, other["version_id"])
    assert resp.status_code == 404


async def test_a_file_missing_from_storage_is_not_found(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    runtime.store.objects.clear()
    assert (await fetch(org["kim"], org["tenant"], body)).status_code == 404
    assert await audit_rows(engine, org, "document.open") == []


async def test_each_file_sent_is_in_the_audit_log(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    await fetch(org["kim"], org["tenant"], body)
    rows = await audit_rows(engine, org, "document.open")
    assert [(str(r[0]), r[1]) for r in rows] == [(await org["kim"].user_id(), body["document_id"])]
    assert rows[0][2] == {"version_id": body["version_id"], "version": 1, "filename": "leave.md"}


async def test_one_person_can_only_open_so_many_a_minute(  # type: ignore[no-untyped-def]
    engine, runtime, org, monkeypatch
) -> None:
    body = await ready(engine, runtime, org)
    await grant_emma(org, body["document_id"])
    monkeypatch.setattr("atlas.api.v1.viewer.FILES_PER_MINUTE", 2)
    t = org["tenant"]
    assert (await fetch(org["kim"], t, body)).status_code == 200
    assert (await fetch(org["kim"], t, body)).status_code == 200
    refused = await fetch(org["kim"], t, body)
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) > 0
    assert (await fetch(org["emma"], t, body)).status_code == 200  # the limit is per person


# -- what a cited passage says about itself -----------------------------------------------------


async def passages(who, tenant, body):  # type: ignore[no-untyped-def]
    resp = await who.call("GET", f"/documents/{body['document_id']}/text", tenant)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_the_text_route_names_the_version_and_each_passage(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    out = await passages(org["kim"], org["tenant"], body)
    assert out["version_id"] == body["version_id"] and out["mime_type"] == "text/markdown"
    assert len({p["chunk_id"] for p in out["passages"]}) == 2


async def test_a_passage_says_where_it_is(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org)
    chunk = (await passages(org["kim"], org["tenant"], body))["passages"][1]["chunk_id"]
    out = (await org["kim"].call("GET", f"/sources/{chunk}", org["tenant"])).json()
    assert out["version_id"] == body["version_id"] and out["ordinal"] == 1
    assert out["mime_type"] == "text/markdown" and out["locator"] == "section"
    assert out["neighbours"] == []  # the passage before is under another heading


def long_section() -> bytes:
    """One heading with enough words for three passages."""
    paragraph = "Rule {n} says that staff must record hours before the end of the week. " * 9
    body = "\n\n".join(paragraph.format(n=n) for n in range(1, 4))
    return f"# Hours\n\n{body}\n".encode()


async def test_the_passages_read_with_it_are_listed(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    body = await ready(engine, runtime, org, "hours.md", long_section())
    all_of_it = (await passages(org["kim"], org["tenant"], body))["passages"]
    assert len(all_of_it) == 3
    middle = all_of_it[1]["chunk_id"]
    out = (await org["kim"].call("GET", f"/sources/{middle}", org["tenant"])).json()
    assert [n["ordinal"] for n in out["neighbours"]] == [0, 2]
    assert [n["text"] for n in out["neighbours"]] == [all_of_it[0]["text"], all_of_it[2]["text"]]
    first = all_of_it[0]["chunk_id"]
    out = (await org["kim"].call("GET", f"/sources/{first}", org["tenant"])).json()
    assert [n["ordinal"] for n in out["neighbours"]] == [1]


async def test_no_neighbours_when_the_model_is_not_given_them(  # type: ignore[no-untyped-def]
    engine, runtime, org, monkeypatch
) -> None:
    from atlas.config import get_settings

    body = await ready(engine, runtime, org, "hours.md", long_section())
    middle = (await passages(org["kim"], org["tenant"], body))["passages"][1]["chunk_id"]
    monkeypatch.setattr(get_settings(), "answer_with_neighbours", False)
    out = (await org["kim"].call("GET", f"/sources/{middle}", org["tenant"])).json()
    assert out["neighbours"] == []


async def test_results_and_answer_sources_say_what_a_position_is(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    from test_parsers_formats import pptx_bytes

    await ready(engine, runtime, org, "deck.pptx", pptx_bytes())
    t = org["tenant"]
    found = (await org["kim"].call("POST", "/search", t, json={"query": "leave"})).json()
    assert [h["locator"] for h in found["hits"]] == ["slide"] * len(found["hits"]) != []
