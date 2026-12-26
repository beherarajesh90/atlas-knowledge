"""What the model is shown around a passage: its neighbours, and how its document begins.

Both read only the document version of a passage that already passed the permission check, so
they show nothing the caller may not read. The passage keeps its id, and a citation still opens
it.
"""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.v1.search import Hit
from atlas.ingestion.chunking import opening_of
from atlas.rag.context import CHARS_PER_TOKEN

MAX_OVERLAP = 300
# Shorter matches are chance: "limit 1" and "12 days" share a "1" and nothing was repeated.
MIN_OVERLAP = 20

Row = tuple[uuid.UUID, int, str | None, str]  # version, ordinal, section, text


def join(first: str, second: str) -> str:
    """Two passages that follow each other, without the words the chunker repeated."""
    longest = min(len(first), len(second), MAX_OVERLAP)
    for size in range(longest, MIN_OVERLAP - 1, -1):
        if first.endswith(second[:size]):
            return first + second[size:]
    return f"{first}\n{second}"


def _is_table(body: str) -> bool:
    lines = body.splitlines()
    return sum(" | " in line for line in lines) * 2 > len(lines)


def widen(
    chosen: list[Hit], places: dict[uuid.UUID, Row], rows: list[Row], budget: int
) -> list[Hit]:
    """Each passage with the one before and after it under the same heading, best first, while
    `budget` tokens last. Stretches that touch become one passage, in document order. Table blocks
    are left alone: each already carries the column names, and their neighbours are only more
    rows."""
    by_place = {(v, o): (section, body) for v, o, section, body in rows}
    spans: list[tuple[Hit, uuid.UUID, set[int]]] = []
    used = sum(len(h.text) for h in chosen) / CHARS_PER_TOKEN
    for hit in chosen:
        if hit.chunk_id not in places:
            spans.append((hit, hit.chunk_id, set()))
            continue
        version, ordinal, section, _ = places[hit.chunk_id]
        own = {ordinal}
        around = () if _is_table(places[hit.chunk_id][3]) else (ordinal - 1, ordinal + 1)
        for other in around:
            near = by_place.get((version, other))
            if near is None or near[0] != section or _is_table(near[1]):
                continue
            cost = len(near[1]) / CHARS_PER_TOKEN
            if used + cost <= budget:
                own.add(other)
                used += cost
        touching = [
            s for s in spans if s[1] == version and s[2] & {o + d for o in own for d in (-1, 0, 1)}
        ]
        if not touching:
            spans.append((hit, version, own))
            continue
        for extra in touching[1:]:
            touching[0][2].update(extra[2])
            spans.remove(extra)
        touching[0][2].update(own)

    out = []
    for hit, version, ordinals in spans:
        body = ""
        for o in sorted(ordinals):
            near = by_place.get((version, o))
            if near:
                body = join(body, near[1]) if body else near[1]
        out.append(hit.model_copy(update={"text": body}) if body else hit)
    return out


async def with_neighbours(db: AsyncSession, chosen: list[Hit], budget: int) -> list[Hit]:
    if not chosen:
        return chosen
    found = await db.execute(
        text(
            "SELECT near.id, near.version_id, near.ordinal, near.section, near.text"
            " FROM chunks own JOIN chunks near ON near.version_id = own.version_id"
            " AND near.tenant_id = own.tenant_id"
            " AND near.ordinal BETWEEN own.ordinal - 1 AND own.ordinal + 1"
            # A picture description is a model's words, so it is never added to a passage, and
            # a passage that is one is not widened.
            " AND near.extraction IS DISTINCT FROM 'described'"
            " AND own.extraction IS DISTINCT FROM 'described'"
            " WHERE own.id = ANY(:ids) AND own.tenant_id = app_tenant()"
        ),
        {"ids": [h.chunk_id for h in chosen]},
    )
    places: dict[uuid.UUID, Row] = {}
    rows: dict[tuple[uuid.UUID, int], Row] = {}
    wanted = {h.chunk_id for h in chosen}
    for chunk, version, ordinal, section, body in found:
        rows[(version, ordinal)] = (version, ordinal, section, body)
        if chunk in wanted:
            places[chunk] = (version, ordinal, section, body)
    return widen(chosen, places, list(rows.values()), budget)


def add_openings(chosen: list[Hit], openings: dict[uuid.UUID, str]) -> list[Hit]:
    """Puts the start of its document above each passage, marked as that. `openings` is by
    passage id; a passage that itself starts the document gets nothing."""
    out = []
    for h in chosen:
        opening = openings.get(h.chunk_id)
        if opening and not " ".join(h.text.split()).startswith(opening[:80]):
            h = h.model_copy(update={"text": f"(The document begins: {opening})\n{h.text}"})
        out.append(h)
    return out


async def with_openings(db: AsyncSession, chosen: list[Hit], characters: int) -> list[Hit]:
    """`add_openings` with the openings read from the database."""
    if not chosen:
        return chosen
    found = await db.execute(
        text(
            "SELECT own.id, first.text FROM chunks own JOIN chunks first"
            " ON first.version_id = own.version_id AND first.tenant_id = own.tenant_id"
            " AND first.ordinal = 0 AND first.extraction IS DISTINCT FROM 'described'"
            " WHERE own.id = ANY(:ids) AND own.tenant_id = app_tenant()"
        ),
        {"ids": [h.chunk_id for h in chosen]},
    )
    openings = {i: opening_of(body, characters) for i, body in found}
    return add_openings(chosen, openings)
