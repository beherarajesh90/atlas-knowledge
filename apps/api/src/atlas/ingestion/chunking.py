"""Split parsed sections into passages for retrieval.

Passages follow paragraph boundaries where possible, stay under a character budget, and repeat a
little of the previous passage so a sentence cut at the boundary is still findable. Every chunk
keeps its heading path and page so answers can point back to the source.
"""

import hashlib
import re
import uuid
from dataclasses import dataclass

from atlas.ingestion.parsers import Section

MAX_CHARS = 1200
OVERLAP_CHARS = 150


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    text: str
    section: str | None
    page: int | None
    extraction: str | None = None


def chunk_id(version_id: uuid.UUID, ordinal: int, text: str) -> uuid.UUID:
    """Stable id, so reprocessing a file with the same result rewrites rows instead of adding more.

    The text is part of the id. Processing a file again can change what a passage says (a scanned
    page read for the first time moves every later passage), and an id kept from before would then
    point at different words than the answer that cited it was written from. With the text in the
    id, the old citation finds nothing and is shown as replaced.
    """
    return uuid.uuid5(
        version_id, f"{ordinal}:{hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()}"
    )


def _pieces(text: str) -> list[str]:
    """Paragraphs, with any paragraph over the budget split on sentences, then hard-cut."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        # Line breaks stay: a table row or list item run into the next is much harder to read.
        para = "\n".join(" ".join(line.split()) for line in para.splitlines() if line.strip())
        if not para:
            continue
        if len(para) <= MAX_CHARS:
            out.append(para)
            continue
        cur = ""
        for sent in re.split(r"(?<=[.!?])\s+", para):
            while len(sent) > MAX_CHARS:
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(sent[:MAX_CHARS])
                sent = sent[MAX_CHARS:]
            if cur and len(cur) + 1 + len(sent) > MAX_CHARS:
                out.append(cur)
                cur = sent
            else:
                cur = f"{cur} {sent}".strip()
        if cur:
            out.append(cur)
    return out


def _tail(text: str) -> str:
    if len(text) <= OVERLAP_CHARS:
        return text
    cut = text[-OVERLAP_CHARS:]
    space = cut.find(" ")
    return cut[space + 1 :] if space != -1 else cut


def opening_of(body: str, characters: int) -> str:
    """The first words of a document, from its first passage."""
    return " ".join(body.split())[:characters]


def indexed_body(body: str, ordinal: int, opening: str) -> str:
    """A passage as search reads it. The first passage already is the opening."""
    return f"{opening}\n{body}" if opening and ordinal else body


def embed_input(section: str | None, body: str) -> str:
    """Headings go into the embedded text so a passage keeps its context in vector space."""
    return f"{section}\n{body}" if section else body


def chunk_sections(sections: list[Section]) -> list[Chunk]:
    chunks: list[Chunk] = []
    for sec in sections:
        cur = ""
        for piece in _pieces(sec.text):
            if cur and len(cur) + 2 + len(piece) > MAX_CHARS:
                chunks.append(Chunk(len(chunks), cur, sec.heading, sec.page, sec.extraction))
                cur = f"{_tail(cur)} {piece}"
            else:
                cur = f"{cur}\n\n{piece}" if cur else piece
        if cur:
            chunks.append(Chunk(len(chunks), cur, sec.heading, sec.page, sec.extraction))
    return chunks
