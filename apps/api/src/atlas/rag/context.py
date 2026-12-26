"""Choosing which passages go to the model: remove repeats, spread across documents and
stay inside a token budget. Ranking comes from search; this only trims."""

import re
from collections import Counter

from atlas.api.v1.search import Hit

CHARS_PER_TOKEN = 3.0  # deliberately low, so the budget errs toward fewer passages
MAX_PER_DOCUMENT = 3
MAX_PASSAGES = 8
_WORD = re.compile(r"\w+")


def _words(text: str) -> str:
    return " " + " ".join(w.lower() for w in _WORD.findall(text)) + " "


def _repeats(a: tuple[str, str], b: tuple[str, str]) -> bool:
    """Under the same heading, one passage's words are all in the other, in order. Passages that
    merely read alike are kept: two countries' policies can differ in a single figure."""
    return a[0] == b[0] and (a[1] in b[1] or b[1] in a[1])


def group_by_document(chosen: list[Hit]) -> list[Hit]:
    """Passages of one document next to each other, documents in the order they first ranked."""
    first: dict[str, int] = {}
    for n, hit in enumerate(chosen):
        first.setdefault(str(hit.document_id), n)
    return sorted(chosen, key=lambda h: first[str(h.document_id)])


def select_passages(
    hits: list[Hit],
    budget_tokens: int,
    dropped: dict[str, str] | None = None,
    *,
    max_passages: int = MAX_PASSAGES,
    per_document: int = MAX_PER_DOCUMENT,
) -> list[Hit]:
    """`dropped`, when given, is filled with why each hit was left out, by chunk id."""
    why = {} if dropped is None else dropped
    chosen: list[Hit] = []
    seen: list[tuple[str, str]] = []
    per_doc: Counter[str] = Counter()
    used = 0
    for hit in hits:
        if len(chosen) >= max_passages:
            why[str(hit.chunk_id)] = "passage_limit"
            continue
        key = str(hit.document_id)
        if per_doc[key] >= per_document:
            why[str(hit.chunk_id)] = "per_document_cap"
            continue
        passage = (_words(hit.section or ""), _words(hit.text))
        if any(_repeats(passage, other) for other in seen):
            why[str(hit.chunk_id)] = "duplicate"
            continue
        cost = int((len(hit.text) + len(hit.document_title) + 40) / CHARS_PER_TOKEN)
        if chosen and used + cost > budget_tokens:
            why[str(hit.chunk_id)] = "budget"
            continue
        chosen.append(hit)
        seen.append(passage)
        per_doc[key] += 1
        used += cost
    return chosen
