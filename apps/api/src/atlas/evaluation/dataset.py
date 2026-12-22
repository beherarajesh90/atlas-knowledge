"""Evaluation dataset loading and validation."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

Kind = Literal[
    "exact",
    "semantic",
    "identifier",
    "multi_chunk",
    "outdated",
    "no_answer",
    "permission",
    "injection",
]


class DocumentMeta(BaseModel):
    department: str
    allowed_groups: list[str]
    status: Literal["current", "superseded"]


class EvalCase(BaseModel):
    id: str
    kind: Kind
    question: str
    caller_groups: list[str]
    relevant_documents: list[str] = Field(default_factory=list)
    expected_answer: str
    should_abstain: bool


class Dataset(BaseModel):
    version: str
    documents: dict[str, DocumentMeta]
    cases: list[EvalCase]

    def visible_to(self, groups: list[str]) -> set[str]:
        """Documents a caller may see: current versions whose allowed groups intersect theirs."""
        return {
            name for name, meta in self.documents.items() if set(meta.allowed_groups) & set(groups)
        }


def load_dataset(root: Path) -> Dataset:
    docs = {
        name: DocumentMeta(**meta)
        for name, meta in json.loads((root / "corpus.json").read_text(encoding="utf-8")).items()
    }
    cases = [
        EvalCase(**json.loads(line))
        for line in (root / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ds = Dataset(version=root.name, documents=docs, cases=cases)
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids")
    for c in cases:
        for rel in c.relevant_documents:
            if rel not in docs:
                raise ValueError(f"{c.id}: unknown document {rel}")
            if rel not in ds.visible_to(c.caller_groups):
                raise ValueError(f"{c.id}: relevant document {rel} is not visible to the caller")
        if c.should_abstain and c.relevant_documents:
            raise ValueError(f"{c.id}: abstain case must have no relevant documents")
        if not (root / "corpus" / next(iter(docs))).exists():
            raise ValueError("corpus files missing")
    return ds
