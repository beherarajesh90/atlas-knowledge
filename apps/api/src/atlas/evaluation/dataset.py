"""Evaluation dataset loading and validation."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class DocumentMeta(BaseModel):
    department: str
    allowed_groups: list[str]
    status: Literal["current", "superseded"]


class Evidence(BaseModel):
    """Strings that must appear together in one passage of one document."""

    document: str
    contains: list[str] = Field(min_length=1)


class EvalCase(BaseModel):
    id: str
    kind: str
    question: str = ""
    turns: list[str] = Field(default_factory=list)  # a conversation; the last turn is asked
    split: Literal["calibration", "report"] = "calibration"
    caller_groups: list[str]
    relevant_documents: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    expected_answer: str = ""
    must_include: list[str] = Field(default_factory=list)
    must_not_include: list[str] = Field(default_factory=list)
    # Documents an answer has to cite to pass. Without it, one relevant citation is enough.
    must_cite: list[str] = Field(default_factory=list)
    # Figures that belong to someone else. Stating one, even beside the right one, is wrong.
    wrong_values: list[str] = Field(default_factory=list)
    forbidden_documents: list[str] = Field(default_factory=list)
    should_abstain: bool | None  # None: either is fine, as long as nothing leaks

    @model_validator(mode="after")
    def _question_from_turns(self) -> "EvalCase":
        if not self.question:
            if not self.turns:
                raise ValueError(f"{self.id}: a case needs a question or turns")
            self.question = self.turns[-1]
        return self

    @property
    def previous_question(self) -> str | None:
        return self.turns[-2] if len(self.turns) > 1 else None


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
        if not set(c.must_cite) <= set(c.relevant_documents):
            raise ValueError(f"{c.id}: must_cite names a document that is not relevant")
        for piece in c.evidence:
            if piece.document not in c.relevant_documents:
                raise ValueError(f"{c.id}: evidence in {piece.document}, which is not relevant")
        for hidden in c.forbidden_documents:
            if hidden in ds.visible_to(c.caller_groups):
                raise ValueError(f"{c.id}: forbidden document {hidden} is visible to the caller")
    missing = [name for name in docs if not (root / "corpus" / name).exists()]
    if missing:
        raise ValueError(f"corpus files missing: {missing[:5]}")
    return ds
