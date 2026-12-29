"""API keys and the MCP endpoint: who a key is, what it reaches, and the protocol rules."""

# ruff: noqa: F811

import json
import uuid

import psycopg
import pytest

from atlas.api import mcp
from atlas.auth import api_keys
from helpers import add_member
from test_answers import doc_ready, org  # noqa: F401  (org is a fixture)

SECRET = b"# Salaries\n\nThe managing director earns 900000 a year.\n"


@pytest.fixture
async def shared(engine, runtime, org):  # type: ignore[no-untyped-def]
    """A leave policy emma can read, and a salary sheet only kim can."""
    org["doc"] = (await doc_ready(engine, runtime, org, share_with=org["emma"]))["document_id"]
    secret = await doc_ready(engine, runtime, org, data=SECRET, title="Salaries", name="pay.md")
    org["secret"] = secret["document_id"]
    await allow(org)
    return org


async def allow(o, on=True):  # type: ignore[no-untyped-def]
    r = await o["alice"].call(
        "PUT",
        "/admin/settings",
        o["tenant"],
        json={"answers_per_user_hour": 60, "answers_per_tenant_day": 2000, "allow_api_keys": on},
    )
    assert r.status_code == 200, r.text


async def make_key(o, who="emma", **body):  # type: ignore[no-untyped-def]
    r = await o[who].call("POST", "/api-keys", o["tenant"], json={"name": "my tool", **body})
    assert r.status_code == 201, r.text
    return r.json()


async def rpc(client, key, method, params=None, headers=None, raw=None):  # type: ignore[no-untyped-def]
    message = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return await client.post(
        "/mcp",
        content=json.dumps(message) if raw is None else raw,
        headers={"Authorization": f"Bearer {key}", **(headers or {})},
    )


async def tool(client, key, name, **arguments):  # type: ignore[no-untyped-def]
    r = await rpc(client, key, "tools/call", {"name": name, "arguments": arguments})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    body = result["content"][0]["text"]
    if result["isError"]:
        return {"error": body}
    note, data = body.split("\n", 1)
    assert note == mcp.NOTE
    return json.loads(data)


async def test_a_key_is_shown_once_and_only_its_hash_is_kept(shared, db_admin_dsn) -> None:  # type: ignore[no-untyped-def]
    made = await make_key(shared)
    assert made["key"].startswith("atlas_") and len(made["key"]) >= 48
    listed = (await shared["emma"].call("GET", "/api-keys", shared["tenant"])).json()
    assert listed["allowed"] is True
    assert "key" not in listed["keys"][0] and listed["keys"][0]["ending"] == made["key"][-4:]
    with psycopg.connect(db_admin_dsn) as conn:
        stored = conn.execute("SELECT key_hash FROM api_keys").fetchone()
    assert stored == (api_keys.digest(made["key"]),)


async def test_who_may_make_list_and_revoke(shared) -> None:  # type: ignore[no-untyped-def]
    t = shared["tenant"]
    made = await make_key(shared)
    path = f"/api-keys/{made['id']}"
    # Another member can't revoke it, or learn that it exists.
    assert (await shared["kim"].call("DELETE", path, t)).status_code == 404
    assert (await shared["kim"].call("GET", "/api-keys", t)).json()["keys"] == []
    assert (await shared["emma"].call("GET", "/admin/api-keys", t)).status_code == 403
    every = (await shared["alice"].call("GET", "/admin/api-keys", t)).json()
    assert [k["owner"] for k in every] == ["emma@example.test"] and "key" not in every[0]
    assert (await shared["alice"].call("DELETE", path, t)).status_code == 204
    r = await shared["emma"].call("POST", "/api-keys", t, json={"name": "x", "days": 91})
    assert r.status_code == 422
    await allow(shared, False)
    r = await shared["emma"].call("POST", "/api-keys", t, json={"name": "x"})
    assert r.status_code == 403


async def test_a_key_works_on_no_other_route(shared, client) -> None:  # type: ignore[no-untyped-def]
    made = await make_key(shared)
    headers = {"Authorization": f"Bearer {made['key']}", "X-Tenant-ID": str(shared["tenant"])}
    for method, path in (
        ("GET", "/api/v1/me"),
        ("GET", "/api/v1/documents"),
        ("POST", "/api/v1/search"),
        ("GET", "/api/v1/api-keys"),
    ):
        r = await client.request(method, path, headers=headers, json={"query": "leave"})
        assert r.status_code == 401, path


@pytest.mark.parametrize("why", ["expired", "revoked", "off", "removed", "disabled", "auditor"])
async def test_every_refused_key_gets_the_same_answer(shared, client, db_admin_dsn, why) -> None:  # type: ignore[no-untyped-def]
    made = await make_key(shared)
    assert (await rpc(client, made["key"], "ping")).status_code == 200
    statements = {
        "expired": "UPDATE api_keys SET created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 day'",
        "revoked": "UPDATE api_keys SET revoked_at = now()",
        "off": "UPDATE tenant_settings SET allow_api_keys = false",
        "removed": "UPDATE tenant_memberships SET status = 'suspended' WHERE user_id ="
        " (SELECT user_id FROM api_keys)",
        "disabled": "UPDATE users SET status = 'disabled' WHERE id ="
        " (SELECT user_id FROM api_keys)",
        "auditor": "UPDATE tenant_memberships SET role = 'auditor' WHERE user_id ="
        " (SELECT user_id FROM api_keys)",
    }
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute(statements[why])
    refused = await rpc(client, made["key"], "ping")
    unknown = await rpc(client, api_keys.new_key(), "ping")
    assert refused.status_code == unknown.status_code == 401
    assert refused.content == unknown.content == b""
    assert refused.headers["www-authenticate"] == "Bearer"


async def test_a_signed_in_token_is_not_a_key(shared, client) -> None:  # type: ignore[no-untyped-def]
    assert (await rpc(client, shared["kim"].token, "ping")).status_code == 401
    assert (await client.post("/mcp", content="{}")).status_code == 401


async def test_the_tools_return_only_what_the_holder_can_read(shared, client) -> None:  # type: ignore[no-untyped-def]
    emma = (await make_key(shared))["key"]
    kim = (await make_key(shared, "kim"))["key"]

    found = await tool(client, emma, "search", query="managing director salary")
    assert shared["secret"] not in {r["document_id"] for r in found["results"]}
    assert "900000" not in json.dumps(found)
    listed = await tool(client, emma, "list_documents")
    assert [d["title"] for d in listed["documents"]] == ["Leave policy"]
    theirs = await tool(client, kim, "search", query="managing director salary")
    hit = next(r for r in theirs["results"] if r["document_id"] == shared["secret"])

    hidden = [
        await tool(client, emma, "read", document_id=shared["secret"]),
        await tool(client, emma, "read", chunk_id=hit["chunk_id"]),
        await tool(client, emma, "read", document_id=str(uuid.uuid4())),
    ]
    assert hidden == [{"error": "Not found."}] * 3
    scoped = await tool(client, emma, "search", query="salary", document_id=shared["secret"])
    assert "error" in scoped and "Salaries" not in scoped["error"]

    read = await tool(client, kim, "read", chunk_id=hit["chunk_id"])
    assert read["title"] == "Salaries" and "900000" in read["passages"][0]["text"]
    start = await tool(client, emma, "read", document_id=shared["doc"])
    assert start["passages"]


async def test_a_key_stays_in_its_own_workspace(shared, client, actor) -> None:  # type: ignore[no-untyped-def]
    other = actor("zed")
    there = (await other.call("POST", "/workspaces", json={"name": "Other"})).json()["id"]
    body = {"answers_per_user_hour": 60, "answers_per_tenant_day": 2000, "allow_api_keys": True}
    await other.call("PUT", "/admin/settings", there, json=body)
    r = await other.call("POST", "/api-keys", there, json={"name": "z"})
    key = r.json()["key"]
    assert (await tool(client, key, "list_documents"))["documents"] == []
    assert await tool(client, key, "read", document_id=shared["doc"]) == {"error": "Not found."}


async def test_calls_are_audited_with_ids_and_no_text(shared, client) -> None:  # type: ignore[no-untyped-def]
    key = (await make_key(shared))["key"]
    await tool(client, key, "search", query="annual leave staff")
    events = (await shared["alice"].call("GET", "/admin/audit-events", shared["tenant"])).text
    assert "mcp.search" in events and "api_key.create" in events and shared["doc"] in events
    assert "annual leave" not in events and key not in events


async def test_the_hourly_limit(shared, client, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(mcp, "CALLS_PER_HOUR", 2)
    key = (await make_key(shared))["key"]
    for _ in range(2):
        assert "documents" in await tool(client, key, "list_documents")
    assert "Limit of 2 calls" in (await tool(client, key, "list_documents"))["error"]
    # A second key is the same person, so the same count.
    again = (await make_key(shared))["key"]
    assert "error" in await tool(client, again, "list_documents")


@pytest.mark.parametrize("how", ["removed and invited back", "auditor and back"])
async def test_a_key_does_not_come_back_with_its_owner(shared, client, how) -> None:  # type: ignore[no-untyped-def]
    t = shared["tenant"]
    key = (await make_key(shared))["key"]
    emma = await shared["emma"].user_id()
    if how == "auditor and back":
        for role in ("auditor", "employee"):
            r = await shared["alice"].call("PATCH", f"/members/{emma}", t, json={"role": role})
            assert r.status_code == 200, r.text
    else:
        r = await shared["alice"].call("DELETE", f"/members/{emma}", t)
        assert r.status_code == 204, r.text
        await add_member(shared["alice"], t, shared["emma"], "emma@example.test", "employee")
    assert (await rpc(client, key, "ping")).status_code == 401
    assert (await make_key(shared))["key"] != key  # a new one is fine


async def test_a_key_revoked_after_it_was_accepted_reads_nothing(  # type: ignore[no-untyped-def]
    shared, engine, runtime, db_admin_dsn
) -> None:
    made = await make_key(shared)
    holder = await api_keys.authenticate(engine, made["key"], None)
    assert holder is not None
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute("UPDATE api_keys SET revoked_at = now()")
    result = await mcp.call_tool(engine, runtime, holder, "list_documents", {})
    assert result["isError"] and "Leave" not in result["content"][0]["text"]


async def test_search_keeps_the_heading_and_says_what_was_recognised(shared, client) -> None:  # type: ignore[no-untyped-def]
    key = (await make_key(shared, "kim"))["key"]
    found = await tool(client, key, "search", query="managing director salary")
    hit = next(r for r in found["results"] if r["document_id"] == shared["secret"])
    assert hit["section"] == "Salaries" and hit["locator"] == "section"


async def test_a_refused_call_is_audited_too(shared, client) -> None:  # type: ignore[no-untyped-def]
    key = (await make_key(shared))["key"]
    await tool(client, key, "read", document_id=shared["secret"])
    events = (await shared["alice"].call("GET", "/admin/audit-events", shared["tenant"])).json()
    read = [e for e in events["items"] if e["action"] == "mcp.read"]
    assert [e["outcome"] for e in read] == ["denied"]


async def test_odd_requests_get_a_protocol_error(shared, client) -> None:  # type: ignore[no-untyped-def]
    key = (await make_key(shared))["key"]
    r = await rpc(client, key, "", raw='{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}')
    assert r.status_code == 200 and r.json()["id"] == "\ud800"
    r = await rpc(client, key, "", raw='{"jsonrpc":"2.0","id":{"a":1},"method":"ping"}')
    assert r.json()["error"]["code"] == -32600


async def test_protocol_rules(shared, client) -> None:  # type: ignore[no-untyped-def]
    key = (await make_key(shared))["key"]
    init = await rpc(client, key, "initialize", {"protocolVersion": "2030-01-01"})
    result = init.json()["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "atlas-knowledge"
    assert (await rpc(client, key, "ping")).json()["result"] == {}

    tools = (await rpc(client, key, "tools/list")).json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["search", "read", "list_documents"]
    assert all(t["inputSchema"]["type"] == "object" for t in tools)

    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    r = await rpc(client, key, "", raw=note)
    assert r.status_code == 202 and r.content == b""
    assert (await client.get("/mcp")).status_code == 405

    r = await rpc(client, key, "ping", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = await rpc(client, key, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
    assert r.status_code == 400
    r = await rpc(client, key, "ping", headers={"MCP-Protocol-Version": "2025-06-18"})
    assert r.status_code == 200

    r = await rpc(client, key, "", raw='[{"jsonrpc":"2.0","id":1,"method":"ping"}]')
    assert r.status_code == 400 and r.json()["error"]["code"] == -32600
    r = await rpc(client, key, "", raw="{")
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700
    r = await rpc(client, key, "", raw="[" * 100_000)
    assert r.status_code in (400, 413)
    assert (await rpc(client, key, "resources/list")).json()["error"]["code"] == -32601
    r = await rpc(client, key, "tools/call", {"name": "delete_everything"})
    assert r.json()["error"]["code"] == -32602
    bad = await tool(client, key, "search", query="x", tenant_id="other")
    assert "Invalid tenant_id" in bad["error"]
