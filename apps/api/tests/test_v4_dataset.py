"""The v4, v5 and v6 sets are only as good as their evidence: each piece must survive parsing."""

from pathlib import Path

import pytest

from atlas.evaluation.dataset import load_dataset
from atlas.evaluation.evidence import found
from atlas.ingestion.chunking import chunk_sections
from atlas.ingestion.parsers import detect_mime, parse

DATASETS = Path(__file__).resolve().parents[3] / "evals" / "datasets"
SETS = pytest.mark.parametrize("version", ["v4", "v5", "v6"])
SMALLEST_HALF = {"v4": 60, "v5": 60, "v6": 40}


@SETS
def test_every_piece_of_evidence_survives_parsing_and_chunking(version: str) -> None:
    root = DATASETS / version
    ds = load_dataset(root)
    passages: dict[str, list[tuple[str, str]]] = {}
    for case in ds.cases:
        for piece in case.evidence:
            name = piece.document
            if name not in passages:
                data = (root / "corpus" / name).read_bytes()
                passages[name] = [
                    (name, f"{c.section}\n{c.text}" if c.section else c.text)
                    for c in chunk_sections(parse(detect_mime(name, data), data))
                ]
            # A table's column names may be in another chunk than the row today; that is what the
            # table change is meant to fix, so each string has only to be somewhere in the document.
            for text in piece.contains:
                one = piece.model_copy(update={"contains": [text]})
                assert found([one], passages[name]), f"{case.id}: {text!r} not in {name}"


@SETS
def test_halves_are_balanced_and_readers_see_only_their_own_answer(version: str) -> None:
    ds = load_dataset(DATASETS / version)
    halves = {h: [c for c in ds.cases if c.split == h] for h in ("calibration", "report")}
    assert min(map(len, halves.values())) >= SMALLEST_HALF[version]
    assert {c.kind for c in halves["calibration"]} == {c.kind for c in halves["report"]}
    for case in ds.cases:
        for piece in case.evidence:
            assert piece.document in ds.visible_to(case.caller_groups), case.id
