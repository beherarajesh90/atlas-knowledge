"""Did retrieval bring back the passage that answers, and how two runs differ case by case."""

from typing import Any

from atlas.evaluation.dataset import Evidence


def _plain(text: str) -> str:
    return " ".join(text.casefold().split())


def found(evidence: list[Evidence], passages: list[tuple[str, str]]) -> bool:
    """`passages` are (document name, heading and text). Every piece of evidence needs one passage
    of its own document that holds all of its strings."""
    plain = [(doc, _plain(text)) for doc, text in passages]
    return all(
        any(
            doc == piece.document and all(_plain(s) in text for s in piece.contains)
            for doc, text in plain
        )
        for piece in evidence
    )


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Questions gained and lost in context between two runs over the same set."""
    old = {c["id"]: c["in_context"] for c in before["cases"] if "in_context" in c}
    new = {c["id"]: c["in_context"] for c in after["cases"] if "in_context" in c}
    shared = sorted(old.keys() & new.keys())
    return {
        "wins": [i for i in shared if new[i] and not old[i]],
        "losses": [i for i in shared if old[i] and not new[i]],
        "compared": len(shared),
    }
