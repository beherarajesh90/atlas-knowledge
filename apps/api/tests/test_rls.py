"""Row-level security and database constraints, tested directly as the runtime role."""

import uuid

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

from atlas.db.session import request_session


@pytest.fixture
def two_tenants(db_admin_dsn: str) -> dict[str, uuid.UUID]:
    """Two tenants, each with an owner and one document, created as the superuser."""
    ids = {k: uuid.uuid4() for k in ("ta", "tb", "ua", "ub", "da", "db")}
    with psycopg.connect(db_admin_dsn, autocommit=True) as c:
        for u, sub in (("ua", "a"), ("ub", "b")):
            c.execute(
                "INSERT INTO users (id, identity_subject, email) VALUES (%s, %s, %s)",
                (ids[u], sub, f"{sub}@x.test"),
            )
        for t, u, d, n in (("ta", "ua", "da", "A"), ("tb", "ub", "db", "B")):
            c.execute("INSERT INTO tenants (id, name) VALUES (%s, %s)", (ids[t], n))
            c.execute(
                "INSERT INTO tenant_memberships (tenant_id, user_id, role)"
                " VALUES (%s, %s, 'admin')",
                (ids[t], ids[u]),
            )
            c.execute(
                "INSERT INTO documents (id, tenant_id, title, owner_id) VALUES (%s, %s, %s, %s)",
                (ids[d], ids[t], f"doc {n}", ids[u]),
            )
    return ids


async def test_no_context_sees_nothing(engine: AsyncEngine, two_tenants: dict) -> None:
    async with request_session(engine) as s:
        for table in ("documents", "tenant_memberships", "tenants", "users", "groups"):
            n = (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608
            assert n == 0, table


async def test_tenant_context_sees_only_its_rows(engine: AsyncEngine, two_tenants: dict) -> None:
    async with request_session(engine, user_id=two_tenants["ua"], tenant_id=two_tenants["ta"]) as s:
        titles = (await s.execute(text("SELECT title FROM documents"))).scalars().all()
    assert titles == ["doc A"]


async def test_tenant_a_context_cannot_read_tenant_b_by_id(
    engine: AsyncEngine, two_tenants: dict
) -> None:
    async with request_session(engine, user_id=two_tenants["ua"], tenant_id=two_tenants["ta"]) as s:
        row = (
            await s.execute(text("SELECT 1 FROM documents WHERE id = :i"), {"i": two_tenants["db"]})
        ).first()
    assert row is None


async def test_cannot_insert_into_another_tenant(engine: AsyncEngine, two_tenants: dict) -> None:
    with pytest.raises(DBAPIError):
        async with request_session(
            engine, user_id=two_tenants["ua"], tenant_id=two_tenants["ta"]
        ) as s:
            await s.execute(
                text("INSERT INTO documents (tenant_id, title, owner_id) VALUES (:t, 'x', :u)"),
                {"t": two_tenants["tb"], "u": two_tenants["ub"]},
            )


async def test_cannot_update_or_delete_another_tenants_rows(
    engine: AsyncEngine, two_tenants: dict, db_admin_dsn: str
) -> None:
    async with request_session(engine, user_id=two_tenants["ua"], tenant_id=two_tenants["ta"]) as s:
        upd = await s.execute(
            text("UPDATE documents SET title = 'pwned' WHERE id = :i"), {"i": two_tenants["db"]}
        )
        dele = await s.execute(
            text("DELETE FROM documents WHERE id = :i"), {"i": two_tenants["db"]}
        )
    assert upd.rowcount == 0 and dele.rowcount == 0  # type: ignore[attr-defined]
    with psycopg.connect(db_admin_dsn) as c:
        assert c.execute(
            "SELECT title FROM documents WHERE id = %s", (two_tenants["db"],)
        ).fetchone() == ("doc B",)


async def test_context_does_not_leak_across_pooled_connections(
    engine: AsyncEngine, two_tenants: dict
) -> None:
    async with request_session(engine, user_id=two_tenants["ua"], tenant_id=two_tenants["ta"]) as s:
        assert (await s.execute(text("SELECT app_tenant()"))).scalar_one() == two_tenants["ta"]
    # Same pool, so likely the same connection. The setting must be gone.
    async with request_session(engine) as s:
        assert (await s.execute(text("SELECT app_tenant()"))).scalar_one() is None
        assert (await s.execute(text("SELECT count(*) FROM documents"))).scalar_one() == 0


async def test_runtime_role_is_not_privileged(engine: AsyncEngine) -> None:
    async with request_session(engine) as s:
        row = (
            await s.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            )
        ).one()
    assert tuple(row) == (False, False)


async def test_composite_fk_blocks_cross_tenant_group_membership(
    two_tenants: dict, db_admin_dsn: str
) -> None:
    with psycopg.connect(db_admin_dsn, autocommit=True) as c:
        gid = uuid.uuid4()
        c.execute(
            "INSERT INTO groups (id, tenant_id, name) VALUES (%s, %s, 'g')",
            (gid, two_tenants["ta"]),
        )
        # User ub belongs to tenant B only, so adding them to a tenant A group must fail.
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute(
                "INSERT INTO group_memberships (tenant_id, group_id, user_id) VALUES (%s, %s, %s)",
                (two_tenants["ta"], gid, two_tenants["ub"]),
            )
        # And a membership row claiming tenant B for a tenant A group must fail too.
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute(
                "INSERT INTO group_memberships (tenant_id, group_id, user_id) VALUES (%s, %s, %s)",
                (two_tenants["tb"], gid, two_tenants["ub"]),
            )


async def test_document_owner_must_belong_to_the_same_tenant(
    two_tenants: dict, db_admin_dsn: str
) -> None:
    with (
        psycopg.connect(db_admin_dsn, autocommit=True) as c,
        pytest.raises(psycopg.errors.ForeignKeyViolation),
    ):
        c.execute(
            "INSERT INTO documents (tenant_id, title, owner_id) VALUES (%s, 'x', %s)",
            (two_tenants["ta"], two_tenants["ub"]),
        )


async def test_audit_log_is_append_only_for_the_runtime_role(
    engine: AsyncEngine, two_tenants: dict
) -> None:
    ctx = {"user_id": two_tenants["ua"], "tenant_id": two_tenants["ta"]}
    async with request_session(engine, **ctx) as s:
        await s.execute(
            text(
                "INSERT INTO audit_events (tenant_id, actor_id, action, resource_type, outcome)"
                " VALUES (app_tenant(), app_user(), 'test', 'x', 'success')"
            )
        )
    for stmt in ("UPDATE audit_events SET action = 'tampered'", "DELETE FROM audit_events"):
        with pytest.raises(ProgrammingError):
            async with request_session(engine, **ctx) as s:
                await s.execute(text(stmt))


async def test_runtime_role_cannot_create_users_or_tenants_directly(
    engine: AsyncEngine, two_tenants: dict
) -> None:
    with pytest.raises(ProgrammingError):
        async with request_session(engine, user_id=two_tenants["ua"]) as s:
            await s.execute(text("INSERT INTO tenants (name) VALUES ('rogue')"))
    with pytest.raises(ProgrammingError):
        async with request_session(engine) as s:
            await s.execute(
                text("INSERT INTO users (identity_subject, email) VALUES ('rogue', 'r@x.test')")
            )
