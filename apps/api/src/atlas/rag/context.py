"""Choosing which passages go to the model: remove near-duplicates, spread across documents and
stay inside a token budget. Ranking comes from search; this only trims."""

import re
from collections import Counter

from atlas.api.v1.search import Hit

CHARS_PER_TOKEN = 3.0  # deliberately low, so the budget errs toward fewer passages
MAX_PER_DOCUMENT = 3
MAX_PASSAGES = 8
_WORD = re.compile(r"\w+")


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = [w.lower() for w in _WORD.findall(text)]
    if len(words) < 5:
        return {tuple(words)} if words else set()
    return {tuple(words[i : i + 5]) for i in range(len(words) - 4)}


def _similar(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> bool:
    if not a or not b:
        return False
    return len(a & b) / min(len(a), len(b)) >= 0.7


def select_passages(
    hits: list[Hit], budget_tokens: int, dropped: dict[str, str] | None = None
) -> list[Hit]:
    """`dropped`, when given, is filled with why each hit was left out, by chunk id."""
    why = {} if dropped is None else dropped
    chosen: list[Hit] = []
    shingles: list[set[tuple[str, ...]]] = []
    per_doc: Counter[str] = Counter()
    used = 0
    for hit in hits:
        if len(chosen) >= MAX_PASSAGES:
            why[str(hit.chunk_id)] = "passage_limit"
            continue
        key = str(hit.document_id)
        if per_doc[key] >= MAX_PER_DOCUMENT:
            why[str(hit.chunk_id)] = "per_document_cap"
            continue
        sh = _shingles(hit.text)
        if any(_similar(sh, other) for other in shingles):
            why[str(hit.chunk_id)] = "duplicate"
            continue
        cost = int((len(hit.text) + len(hit.document_title) + 40) / CHARS_PER_TOKEN)
        if chosen and used + cost > budget_tokens:
            why[str(hit.chunk_id)] = "budget"
            continue
        chosen.append(hit)
        shingles.append(sh)
        per_doc[key] += 1
        used += cost
    return chosen
