"""Questions the documents didn't answer, kept without saying who asked.

A question is kept only when the workspace collects them, the asking page said it had shown the
notice, the question is the first of a conversation and has no scope, and the answer was "I
couldn't find that". The embedding is computed on this machine and lets similar questions be
grouped when a curator reads the list.
"""

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

KEPT_DAYS = 90
SAME_TOPIC = 0.85  # cosine similarity of two questions that belong in one group
GROUPED = 500  # the newest questions looked at when grouping


@dataclass(frozen=True)
class Candidate:
    """A question that would be kept if its answer turns out to be an abstention."""

    embedding: list[float]
    model: str


async def collecting(db: AsyncSession) -> bool:
    row = await db.execute(
        text("SELECT collect_gaps FROM tenant_settings WHERE tenant_id = app_tenant()")
    )
    return bool(row.scalar_one_or_none())


async def record(db: AsyncSession, question: str, candidate: Candidate) -> None:
    # Looked at again here: an admin may have turned collecting off while the answer was written.
    await db.execute(
        text(
            "INSERT INTO content_gaps (tenant_id, question, embedding, model)"
            " SELECT app_tenant(), :q, CAST(:e AS real[]), :m FROM tenant_settings"
            " WHERE tenant_id = app_tenant() AND collect_gaps"
        ),
        {"q": question, "e": candidate.embedding, "m": candidate.model},
    )


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / size if size else 0.0


@dataclass(frozen=True)
class Gap:
    id: str
    question: str
    day: date
    embedding: list[float]


def group(gaps: list[Gap]) -> list[list[Gap]]:
    """Newest first: each question joins the first group whose first question is close to it,
    or starts one."""
    if not gaps:
        return []
    vectors = np.asarray([g.embedding for g in gaps], dtype=np.float32)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
    heads: list[int] = []  # the row of each group's first question
    groups: list[list[Gap]] = []
    for row, gap in enumerate(gaps):
        near = np.flatnonzero(vectors[heads] @ vectors[row] >= SAME_TOPIC)
        if near.size:
            groups[int(near[0])].append(gap)
        else:
            heads.append(row)
            groups.append([gap])
    return groups


async def prune(engine: AsyncEngine, *, now: datetime | None = None) -> int:
    """Delete questions older than the period they are kept. Returns how many went."""
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=KEPT_DAYS)).date()
    async with engine.begin() as conn:
        row = await conn.execute(text("SELECT atlas_prune_gaps(:cutoff)"), {"cutoff": cutoff})
        return int(row.scalar_one())
