"""What a person chose to share with curators, and what is removed with a document."""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.rag.prompt import ABSTAIN_TEXT


async def share(db: AsyncSession, message_id: uuid.UUID) -> bool:
    """Copy one of the caller's own answers into a report: the question before it, the answer and
    every passage behind it. The caller must have checked that the person can still see it.
    Sharing again replaces the copy. False when nothing could be copied."""
    found = (
        await db.execute(
            text(
                "SELECT m.content, m.status, q.content FROM messages m"
                " JOIN LATERAL (SELECT content FROM messages q WHERE q.role = 'user'"
                " AND q.conversation_id = m.conversation_id AND q.seq < m.seq"
                " ORDER BY q.seq DESC LIMIT 1) q ON true"
                " WHERE m.id = :m AND m.status IN ('complete', 'abstained', 'ungrounded')"
            ),
            {"m": message_id},
        )
    ).first()
    if found is None:
        return False
    answer, status, question = found
    abstained = status == "abstained"
    if not abstained:
        # Held until this is saved, so a document can't be deleted underneath the copy. One
        # already on its way out is waited for, and then nothing is copied.
        held = (
            await db.execute(
                text(
                    "SELECT d.id FROM documents d WHERE d.status = 'active' AND d.id IN"
                    " (SELECT document_id FROM answer_sources WHERE message_id = :m)"
                    " FOR SHARE OF d"
                ),
                {"m": message_id},
            )
        ).all()
        wanted = (
            await db.execute(
                text(
                    "SELECT count(DISTINCT document_id) FROM answer_sources WHERE message_id = :m"
                ),
                {"m": message_id},
            )
        ).scalar_one()
        if len(held) != wanted:
            await remove(db, message_id)  # an older copy would pass for this one
            return False
    report_id = uuid.uuid4()
    await remove(db, message_id)
    await db.execute(
        text(
            "INSERT INTO feedback_reports (id, tenant_id, message_id, question, answer, status)"
            " VALUES (:i, app_tenant(), :m, :q, :a, :s)"
        ),
        {
            "i": report_id,
            "m": message_id,
            "q": question,
            # An abstention says nothing about what the person may or may not read.
            "a": ABSTAIN_TEXT if abstained else answer,
            "s": status,
        },
    )
    if abstained:
        return True
    await db.execute(
        text(
            "INSERT INTO report_sources (tenant_id, report_id, rank, document_id, chunk_id,"
            " cited, passage)"
            " SELECT app_tenant(), :i, s.rank, s.document_id, s.chunk_id, s.cited, c.text"
            " FROM answer_sources s LEFT JOIN chunks c ON c.id = s.chunk_id"
            " AND c.tenant_id = s.tenant_id AND c.document_id = s.document_id"
            " WHERE s.message_id = :m"
        ),
        {"i": report_id, "m": message_id},
    )
    return True


async def remove(db: AsyncSession, message_id: uuid.UUID) -> None:
    await db.execute(
        text("DELETE FROM feedback_reports WHERE tenant_id = app_tenant() AND message_id = :m"),
        {"m": message_id},
    )


async def forget_document(db: AsyncSession, document_id: uuid.UUID) -> None:
    """A document is being deleted: drop the shared copies of its text, and every test case that
    cites it, whole, because the expected phrase may come from it. Deleting a document only
    changes its status, so no foreign key does this."""
    await db.execute(
        text(
            "DELETE FROM feedback_reports WHERE tenant_id = app_tenant() AND id IN"
            " (SELECT report_id FROM report_sources WHERE document_id = :d)"
        ),
        {"d": document_id},
    )
    await db.execute(
        text(
            "DELETE FROM eval_cases WHERE tenant_id = app_tenant() AND id IN"
            " (SELECT case_id FROM eval_case_documents WHERE document_id = :d)"
        ),
        {"d": document_id},
    )
