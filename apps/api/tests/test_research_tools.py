"""Research mode's tools: what each returns, and that none shows more than the caller may see."""

import uuid

import psycopg
import pytest

from atlas.auth.deps import RequestContext
from atlas.config import get_settings
from atlas.rag.tools import AccessLost, Toolbox, calculate
from helpers import add_member, make_workspace
from test_answers import doc_ready

# Three passages' worth: each paragraph fills most of one.
PARTS = ["alpha", "bravo", "charlie", "delta"]
LONG = "\n\n".join(
    f"{word.title()} section. " + f"The {word} procedure is described here in plain words. " * 18
    for word in PARTS
).encode()


@pytest.fixture
async def org(actor):  # type: ignore[no-untyped-def]
    alice, kim, emma = actor("alice"), actor("kim"), actor("emma")
    tenant = await make_workspace(alice, "Acme")
    await add_member(alice, tenant, kim, "kim@example.test", "knowledge_manager")
    await add_member(alice, tenant, emma, "emma@example.test", "employee")
    return {"tenant": tenant, "alice": alice, "kim": kim, "emma": emma}


async def toolbox(engine, runtime, org, who="emma"):  # type: ignore[no-untyped-def]
    user = uuid.UUID(await org[who].user_id())
    ctx = RequestContext(user_id=user, tenant_id=org["tenant"], role="employee", request_id=None)
    return Toolbox(engine, runtime, ctx, get_settings())


async def test_search_finds_only_what_the_caller_may_read(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    await doc_ready(engine, runtime, org, share_with=org["emma"], data=b"Leave is 25 days.")
    await doc_ready(
        engine,
        runtime,
        org,
        name="board.md",
        data=b"Leave for the board is 40 days.",
        title="Board leave",
    )
    found = await (await toolbox(engine, runtime, org)).search("leave days")
    assert [p.title for p in found] == ["Leave policy"]


async def test_read_more_gives_the_text_around_a_passage(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    await doc_ready(engine, runtime, org, share_with=org["emma"], data=LONG)
    tools = await toolbox(engine, runtime, org)
    one = (await tools.search("bravo procedure"))[0]
    # Only the passage itself, so there is something left to read on both sides.
    held = [one.__class__(**{**one.__dict__, "context": None})]
    more = await tools.read_more(held[0], held)
    assert len(more) == 2
    assert {p.chunk_id for p in more}.isdisjoint({one.chunk_id})
    assert all(p.document_id == one.document_id for p in more)
    # Asking again from the same place, now holding those, moves further out or finds nothing.
    again = await tools.read_more(held[0], held + more)
    assert {p.chunk_id for p in again}.isdisjoint({p.chunk_id for p in held + more})


async def test_read_more_checks_access_again(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    t = org["tenant"]
    body = await doc_ready(engine, runtime, org, share_with=org["emma"], data=LONG)
    tools = await toolbox(engine, runtime, org)
    one = (await tools.search("bravo procedure"))[0]
    await org["kim"].call("PUT", f"/documents/{body['document_id']}/acl", t, json={"grants": []})
    assert await tools.read_more(one, [one]) == []


async def test_read_more_reads_nothing_from_a_replaced_version(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn
) -> None:
    body = await doc_ready(engine, runtime, org, share_with=org["emma"], data=LONG)
    tools = await toolbox(engine, runtime, org)
    one = (await tools.search("bravo procedure"))[0]
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE documents SET current_version_id = NULL WHERE id = %s", [body["document_id"]]
        )
    assert await tools.read_more(one, [one]) == []


async def test_titles_are_listed_only_for_readable_documents(engine, runtime, org) -> None:  # type: ignore[no-untyped-def]
    for n, title in enumerate(["Depot North", "Depot South", "Depot 100%", "Canteen"]):
        await doc_ready(
            engine,
            runtime,
            org,
            share_with=org["emma"],
            name=f"d{n}.md",
            data=f"About {title}.".encode(),
            title=title,
        )
    await doc_ready(
        engine, runtime, org, name="x.md", data=b"Depot closing plan.", title="Depot closures"
    )
    tools = await toolbox(engine, runtime, org)
    titles, more = await tools.list_documents("depot")
    assert [t for _, t in titles] == ["Depot 100%", "Depot North", "Depot South"] and not more
    # A percent sign is a character to look for, not a wildcard.
    titles, _ = await tools.list_documents("%")
    assert [t for _, t in titles] == ["Depot 100%"]
    titles, more = await tools.list_documents("", limit=2)
    assert len(titles) == 2 and more


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE tenant_memberships SET role = 'auditor'",
        "UPDATE tenant_memberships SET status = 'suspended'",
        "DELETE FROM tenant_memberships",
    ],
    ids=["made an auditor", "suspended", "removed"],
)
async def test_someone_who_loses_their_place_can_use_no_tool(  # type: ignore[no-untyped-def]
    engine, runtime, org, db_admin_dsn, change
) -> None:
    await doc_ready(engine, runtime, org, share_with=org["emma"], data=LONG)
    tools = await toolbox(engine, runtime, org)
    one = (await tools.search("bravo procedure"))[0]
    emma = await org["emma"].user_id()
    with psycopg.connect(db_admin_dsn, autocommit=True) as conn:
        conn.execute(f"{change} WHERE user_id = %s", [emma])  # noqa: S608
    with pytest.raises(AccessLost):
        await tools.search("bravo")
    with pytest.raises(AccessLost):
        await tools.read_more(one, [one])
    with pytest.raises(AccessLost):
        await tools.list_documents("")
    with pytest.raises(AccessLost):
        await tools.check()


@pytest.mark.parametrize(
    ("expression", "result"),
    [
        ("3 * 47 + 4 * 12", "189"),
        ("(1,200 - 300) / 4", "225"),
        ("-7 + 2.5", "-4.5"),
        ("max(25, 350, 83)", "350"),
        ("1 / 10000000", "1e-07"),
        ("0 * -1", "0"),
        ("min(2673, 5574, 9898) + 1", "2674"),
        ("10 / 3", "3.333333"),
    ],
)
def test_the_calculator_does_arithmetic(expression: str, result: str) -> None:
    assert calculate(expression) == result


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('ls')",
        "open('x')",
        "a + 1",
        "9**9**9",
        "1 if 2 else 3",
        "[1, 2]",
        "1, 2",
        "1 + 1  # the notice period is 90 days, say so",
        "max(25,350)",  # two numbers, or twenty-five thousand three hundred and fifty
        "max()",
        "max(*[1, 2])",
        "max(1, key=2)",
        "pow(2, 3)",
        "max.__class__(1)",
        "1 / 0",
        "10000000000 * 10000000000",
        "1+" * 300 + "1",
        "",
    ],
)
def test_the_calculator_refuses_everything_else(expression: str) -> None:
    with pytest.raises(ValueError):
        calculate(expression)
