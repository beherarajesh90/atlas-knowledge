"""What a question is limited to: the documents of some collections, or one document.

A scope only ever narrows. It is turned into document ids each time a search runs, and those are
filtered by the caller's permissions like everything else.
"""

import uuid
from dataclasses import dataclass
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.auth.deps import RequestContext
from atlas.authz import documents as acl_sql
from atlas.authz.collections import visible
from atlas.authz.policy import can_read_content_by_role
from atlas.errors import not_found


@dataclass(frozen=True)
class Scope:
    collection_ids: tuple[uuid.UUID, ...] = ()
    document_id: uuid.UUID | None = None

    def as_json(self) -> dict[str, Any]:
        """Ids only. Names are looked up when the scope is shown."""
        if self.document_id is not None:
            return {"document_id": str(self.document_id)}
        return {"collection_ids": [str(c) for c in self.collection_ids]}

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> Self | None:
        if not data:
            return None
        document = data.get("document_id")
        return cls(
            tuple(uuid.UUID(c) for c in data.get("collection_ids", [])),
            None if document is None else uuid.UUID(document),
        )


class ScopeIn(BaseModel):
    """As a client sends it: collections or one document. Sending neither is refused, so that a
    client bug cannot turn "these documents" into "all documents"."""

    model_config = ConfigDict(extra="forbid")

    collection_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10)
    document_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        if bool(self.collection_ids) == (self.document_id is not None):
            raise ValueError("Choose one or more collections, or one document.")
        return self

    def to_scope(self) -> Scope:
        return Scope(tuple(dict.fromkeys(self.collection_ids)), self.document_id)


async def documents(db: AsyncSession, scope: Scope) -> list[uuid.UUID]:
    """The active documents in the scope that the caller may read now."""
    if scope.document_id is not None:
        query = "SELECT d.id FROM documents d WHERE d.id = :d"
        params: dict[str, Any] = {"d": scope.document_id}
    else:
        query = (
            "SELECT d.id FROM documents d WHERE EXISTS (SELECT 1 FROM collection_documents cd"
            " WHERE cd.document_id = d.id AND cd.tenant_id = d.tenant_id"
            " AND cd.collection_id = ANY(:c))"
        )
        params = {"c": list(scope.collection_ids)}
    query += f" AND d.tenant_id = app_tenant() AND d.status = 'active' AND {acl_sql.CAN_READ}"
    return list((await db.execute(text(query), params)).scalars())


async def replaced(db: AsyncSession, scope: Scope | None) -> list[uuid.UUID]:
    """The documents to leave out of a search because the caller can read their replacement.
    Choosing one document by itself asks for that one, replaced or not."""
    if scope is not None and scope.document_id is not None:
        return []
    rows = await db.execute(
        text(
            "SELECT d.id FROM documents d WHERE d.tenant_id = app_tenant()"
            f" AND d.replaced_by IS NOT NULL AND {acl_sql.REPLACED}"
        )
    )
    return list(rows.scalars())


async def check(db: AsyncSession, ctx: RequestContext, scope: Scope) -> None:
    """Refuses a scope that names something the caller cannot see, with the same answer as for
    something that does not exist. Called once, when a request starts."""
    if scope.document_id is not None:
        if not await documents(db, scope):
            raise not_found("document", audit=True)
        return
    if len(await visible(db, ctx.role, list(scope.collection_ids))) != len(scope.collection_ids):
        raise not_found("collection")


def refuse_null(value: Any) -> Any:
    """For a request's `scope`: null would read as "search everything", so it has to be left out."""
    if value is None:
        raise ValueError("Leave scope out to search everything.")
    return value


class NamedOut(BaseModel):
    id: uuid.UUID
    name: str | None  # None when it is gone, or no longer the reader's to see


class TitledOut(BaseModel):
    id: uuid.UUID
    title: str | None


class ScopeOut(BaseModel):
    """A saved scope with the names the reader may see today."""

    collections: list[NamedOut] = Field(default_factory=list)
    document: TitledOut | None = None


async def labels(
    db: AsyncSession, ctx: RequestContext, scopes: list[dict[str, Any] | None]
) -> list[ScopeOut | None]:
    """One entry for each saved scope, in order. Names are looked up now, never stored."""
    saved = [Scope.from_json(s) for s in scopes]
    collection_ids = list({c for s in saved if s for c in s.collection_ids})
    document_ids = list({s.document_id for s in saved if s and s.document_id})
    names: dict[uuid.UUID, str] = {}
    titles: dict[uuid.UUID, str] = {}
    if collection_ids:
        names = {i: name for i, name, _ in await visible(db, ctx.role, collection_ids)}
    if document_ids and can_read_content_by_role(ctx.role):
        rows = await db.execute(
            text(
                "SELECT d.id, d.title FROM documents d WHERE d.id = ANY(:ids)"
                f" AND d.tenant_id = app_tenant() AND d.status = 'active' AND {acl_sql.CAN_READ}"
            ),
            {"ids": document_ids},
        )
        titles = {r[0]: r[1] for r in rows.all()}
    out: list[ScopeOut | None] = []
    for s in saved:
        if s is None:
            out.append(None)
        elif s.document_id is not None:
            out.append(
                ScopeOut(document=TitledOut(id=s.document_id, title=titles.get(s.document_id)))
            )
        else:
            out.append(
                ScopeOut(collections=[NamedOut(id=c, name=names.get(c)) for c in s.collection_ids])
            )
    return out
