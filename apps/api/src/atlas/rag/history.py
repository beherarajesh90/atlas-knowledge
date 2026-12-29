"""Reading a conversation back, with access rechecked at read time.

An answer contains text from documents, so being allowed to read the chat is not enough: the
reader must still be allowed to read every document behind each answer. Otherwise revoking a
document would leave its content visible in old conversations. The check fails closed. A source
whose document is gone, deleted or no longer readable withholds the whole answer, and a
withheld turn is never fed back to the model.
"""

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.auth.deps import RequestContext
from atlas.authz import documents as acl_sql
from atlas.authz.policy import can_read_content_by_role
from atlas.ingestion.parsers import locator_label
from atlas.rag.llm import ChatMessage
from atlas.rag.prompt import WITHHELD_TEXT

HISTORY_TURNS = 4
# Stands in for an earlier answer that drew on documents outside the current scope.
OUT_OF_SCOPE = "(Answered from documents outside the current choice.)"
OUTDATED = "(Answered from a document that has since been replaced.)"
_CITATION = re.compile(r"\[\d{1,3}(?:\s*[,;]\s*\d{1,3})*\]")


@dataclass
class SourceView:
    rank: int
    document_id: uuid.UUID
    chunk_id: uuid.UUID
    cited: bool
    similarity: float | None
    title: str
    section: str | None
    page: int | None
    text: str | None  # None when the passage was replaced by a newer version of the file
    locator: str = "section"  # what `page` means for the file
    review_overdue: bool = False


@dataclass
class MessageView:
    id: uuid.UUID
    role: str
    content: str
    status: str
    created_at: datetime
    withheld: bool = False
    sources: list[SourceView] = field(default_factory=list)  # what it cites (not inherited)
    # Every passage behind the text, including those inherited from earlier turns. Used when
    # this answer is itself passed on as history.
    # A document only listed by title has no passage.
    refs: list[tuple[uuid.UUID, uuid.UUID | None]] = field(default_factory=list)
    mode: str = "normal"
    trace: list[dict[str, Any]] = field(default_factory=list)  # empty when withheld
    scope: dict[str, Any] | None = None  # what a question was limited to, as ids
    certified_id: uuid.UUID | None = None  # set when this answer was a certified one
    removed: bool = False  # a purge replaced the text with a note


async def load_messages(
    db: AsyncSession, ctx: RequestContext, conversation_id: uuid.UUID
) -> list[MessageView]:
    rows = (
        await db.execute(
            text(
                "SELECT id, role, content, status, created_at, mode, trace, scope, certified_id,"
                " removed_at IS NOT NULL"
                " FROM messages WHERE conversation_id = :c ORDER BY seq"
            ),
            {"c": conversation_id},
        )
    ).all()
    messages = [
        MessageView(
            r[0],
            r[1],
            r[2],
            r[3],
            r[4],
            mode=r[5],
            trace=r[6] or [],
            scope=r[7],
            certified_id=r[8],
            removed=bool(r[9]),
        )
        for r in rows
    ]
    ids = [m.id for m in messages if m.role == "assistant"]
    if not ids:
        return messages
    source_rows = (
        await db.execute(
            text(
                "SELECT s.message_id, s.rank, s.document_id, s.chunk_id, s.cited, s.similarity,"
                " d.title, c.section, c.page, c.text,"
                f" COALESCE(d.status = 'active' AND {acl_sql.CAN_READ}, false) AS ok, s.inherited,"
                f" v.mime_type, {acl_sql.OVERDUE} FROM answer_sources s"
                " LEFT JOIN documents d ON d.id = s.document_id AND d.tenant_id = s.tenant_id"
                " LEFT JOIN document_versions v ON v.id = d.current_version_id"
                " AND v.tenant_id = d.tenant_id"
                " LEFT JOIN chunks c ON c.id = s.chunk_id AND c.tenant_id = s.tenant_id"
                " AND c.document_id = s.document_id AND c.version_id = d.current_version_id"
                " WHERE s.message_id = ANY(:ids) ORDER BY s.message_id, s.rank"
            ),
            {"ids": ids},
        )
    ).all()
    content_ok = can_read_content_by_role(ctx.role)
    by_message: dict[uuid.UUID, list[tuple[SourceView, bool, bool]]] = {}
    for r in source_rows:
        view = SourceView(
            r[1],
            r[2],
            r[3],
            r[4],
            r[5],
            r[6] or "",
            r[7],
            r[8],
            r[9],
            locator_label(r[12] or ""),
            bool(r[13]),
        )
        by_message.setdefault(r[0], []).append((view, bool(r[10]), bool(r[11])))
    for m in messages:
        if m.role != "assistant":
            continue
        entries = by_message.get(m.id, [])
        # An answer with text but no recorded sources cannot be checked, so it is not shown.
        unverifiable = m.status in ("complete", "ungrounded") and not entries and not m.removed
        if not content_ok or unverifiable or any(not ok for _, ok, _ in entries):
            m.withheld = True
            m.content = WITHHELD_TEXT
            m.sources = []
            m.trace = []
        else:
            m.sources = [v for v, _, inherited in entries if not inherited]
            m.refs = [(v.document_id, v.chunk_id) for v, _, _ in entries]
    return messages


def history_for_model(
    messages: list[MessageView],
    allowed: set[uuid.UUID] | None = None,
    replaced: set[uuid.UUID] | None = None,
    skip_certified: bool = False,
) -> tuple[list[ChatMessage], list[tuple[uuid.UUID, uuid.UUID | None]]]:
    """Recent complete turns the caller can still see, without the old passage numbers.

    Also returns the passages behind those turns. The model may restate them in its next answer,
    so that answer must be withheld if any of them stops being readable.

    `allowed` is the documents of the current scope. An answer that drew on anything else is
    replaced by a note, so it can't be repeated, while its question stays so that "and for
    contractors?" still means something. An answer that drew on a document in `replaced` is
    replaced the same way, so that old figures don't come back through the conversation.
    """
    turns: list[tuple[str, str, list[tuple[uuid.UUID, uuid.UUID | None]]]] = []
    pending: str | None = None
    for m in messages:
        if m.role == "user":
            pending = m.content
        elif pending is not None:
            if skip_certified and m.certified_id is not None:
                pending = None  # asked for the model's own answer, so it isn't shown this one
                continue
            if (
                not m.withheld
                and not m.removed
                and m.status in ("complete", "abstained", "ungrounded")
            ):
                turns.append((pending, _CITATION.sub("", m.content).strip(), m.refs))
            pending = None
    out: list[ChatMessage] = []
    refs: list[tuple[uuid.UUID, uuid.UUID | None]] = []
    for question, answer, turn_refs in turns[-HISTORY_TURNS:]:
        if allowed is not None and any(document not in allowed for document, _ in turn_refs):
            answer, turn_refs = OUT_OF_SCOPE, []
        elif replaced and any(document in replaced for document, _ in turn_refs):
            answer, turn_refs = OUTDATED, []
        out.append(ChatMessage("user", question[:1000]))
        out.append(ChatMessage("assistant", answer[:1500]))
        refs.extend(turn_refs)
    return out, list(dict.fromkeys(refs))
