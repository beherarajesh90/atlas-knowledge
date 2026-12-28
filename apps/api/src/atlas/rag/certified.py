"""Certified answers: who one exists for, whether it still holds, and which one a question gets.

A certified answer is copied from documents, so every rule here follows their permissions. It is
served only for its own wording. Nothing is matched by similarity.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.authz import documents as acl_sql

_FINAL = ".?!"

_SOURCE_DOCUMENTS = (
    "certified_sources cs JOIN documents d ON d.id = cs.document_id AND d.tenant_id = cs.tenant_id"
)

# The reader may read every document behind `ca`, and there is at least one. A document that is
# gone or no longer active hides the answer from everyone.
READABLE = f"""(EXISTS (SELECT 1 FROM certified_sources cs WHERE cs.certified_id = ca.id)
  AND NOT EXISTS (SELECT 1 FROM certified_sources cs
    LEFT JOIN documents d ON d.id = cs.document_id AND d.tenant_id = cs.tenant_id
      AND d.status = 'active'
    WHERE cs.certified_id = ca.id AND (d.id IS NULL OR NOT {acl_sql.CAN_READ})))"""

# A passage behind `ca` is no longer in its document, or a document listed by title has a new file.
CHANGED = f"""EXISTS (SELECT 1 FROM {_SOURCE_DOCUMENTS}
  WHERE cs.certified_id = ca.id AND (
    (cs.chunk_id IS NULL AND cs.version_id IS DISTINCT FROM d.current_version_id)
    OR (cs.chunk_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM chunks c
      WHERE c.id = cs.chunk_id AND c.document_id = d.id AND c.tenant_id = d.tenant_id
        AND c.version_id = d.current_version_id))))"""

# A document behind `ca` was replaced by one this reader can read. It counts even after the
# newer document is deleted: the answer is still out of date for people who saw the newer one.
SUPERSEDED = f"""EXISTS (SELECT 1 FROM {_SOURCE_DOCUMENTS}
  JOIN documents newer ON newer.id = d.replaced_by AND newer.tenant_id = d.tenant_id
  WHERE cs.certified_id = ca.id AND newer.current_version_id IS NOT NULL
    AND {acl_sql.can_read("newer")})"""

OVERDUE = f"""(ca.review_by < current_date OR EXISTS (SELECT 1 FROM {_SOURCE_DOCUMENTS}
  WHERE cs.certified_id = ca.id AND {acl_sql.OVERDUE}))"""

REASONS = f"{CHANGED}, {SUPERSEDED}, {OVERDUE}"


def reasons(changed: bool, superseded: bool, overdue: bool) -> list[str]:
    flags = (("changed", changed), ("replaced", superseded), ("overdue", overdue))
    return [name for name, on in flags if on]


def normalise(question: str) -> str:
    """Lower case, single spaces, and without one closing full stop, question or exclamation
    mark. Other punctuation stays: "C#" and "C++" are different questions."""
    plain = " ".join(question.split()).casefold()
    if plain and plain[-1] in _FINAL:
        plain = plain[:-1].rstrip()
    return plain


@dataclass(frozen=True)
class Match:
    id: uuid.UUID
    content: str
    by: str | None  # None when the person who certified it has left
    at: datetime


async def match(db: AsyncSession, question: str, within: set[uuid.UUID] | None) -> Match | None:
    """The certified answer for this wording, if there is exactly one the caller can see and it
    still holds. Ones needing review are counted too, so that one of two going stale never
    leaves the other to be served. The caller checks that the role may read content."""
    wanted = normalise(question)
    if not wanted:
        return None
    rows = (
        await db.execute(
            text(
                f"SELECT ca.id, ca.content, u.email, ca.created_at, {REASONS}"
                " FROM certified_answers ca LEFT JOIN users u ON u.id = ca.created_by"
                " WHERE ca.tenant_id = app_tenant() AND ca.retired_at IS NULL"
                " AND EXISTS (SELECT 1 FROM certified_questions q WHERE q.certified_id = ca.id"
                " AND q.tenant_id = ca.tenant_id AND md5(q.normalised) = md5(:q)"
                " AND q.normalised = :q)"
                f" AND {READABLE} LIMIT 2"
            ),
            {"q": wanted},
        )
    ).all()
    if len(rows) != 1 or any(rows[0][4:7]):
        return None
    found = rows[0]
    if within is not None:
        sources = set(
            (
                await db.execute(
                    text("SELECT document_id FROM certified_sources WHERE certified_id = :c"),
                    {"c": found[0]},
                )
            ).scalars()
        )
        if not sources <= within:
            return None
    return Match(found[0], found[1], found[2], found[3])


async def labels(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """For answers in a conversation that were certified: who and when, for those that still
    hold for this reader. An id that is missing from the result is no longer certified."""
    if not ids:
        return {}
    rows = (
        await db.execute(
            text(
                f"SELECT ca.id, u.email, ca.created_at, {REASONS}"
                " FROM certified_answers ca LEFT JOIN users u ON u.id = ca.created_by"
                " WHERE ca.tenant_id = app_tenant() AND ca.id = ANY(:ids)"
                f" AND ca.retired_at IS NULL AND {READABLE}"
            ),
            {"ids": ids},
        )
    ).all()
    return {r[0]: {"by": r[1], "at": r[2]} for r in rows if not any(r[3:6])}


async def forget_document(db: AsyncSession, document_id: uuid.UUID) -> None:
    """Delete every certified answer that rests on a document being deleted."""
    await db.execute(
        text(
            "DELETE FROM certified_answers WHERE tenant_id = app_tenant() AND id IN"
            " (SELECT certified_id FROM certified_sources WHERE document_id = :d)"
        ),
        {"d": document_id},
    )
