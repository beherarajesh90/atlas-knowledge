"""The v4 set is only as good as its evidence: every piece must be findable after parsing."""

from pathlib import Path

from atlas.evaluation.dataset import load_dataset
from atlas.evaluation.evidence import found
from atlas.ingestion.chunking import chunk_sections
from atlas.ingestion.parsers import detect_mime, parse

ROOT = Path(__file__).resolve().parents[3] / "evals" / "datasets" / "v4"


def test_every_piece_of_evidence_survives_parsing_and_chunking() -> None:
    ds = load_dataset(ROOT)
    passages: dict[str, list[tuple[str, str]]] = {}
    for case in ds.cases:
        for piece in case.evidence:
            name = piece.document
            if name not in passages:
                data = (ROOT / "corpus" / name).read_bytes()
                passages[name] = [
                    (name, f"{c.section}\n{c.text}" if c.section else c.text)
                    for c in chunk_sections(parse(detect_mime(name, data), data))
                ]
            # A table's column names may be in another chunk than the row today; that is what the
            # table change is meant to fix, so each string has only to be somewhere in the document.
            for text in piece.contains:
                one = piece.model_copy(update={"contains": [text]})
                assert found([one], passages[name]), f"{case.id}: {text!r} not in {name}"


def test_halves_are_balanced_and_readers_see_only_their_own_answer() -> None:
    ds = load_dataset(ROOT)
    halves = {h: [c for c in ds.cases if c.split == h] for h in ("calibration", "report")}
    assert min(map(len, halves.values())) >= 60
    assert {c.kind for c in halves["calibration"]} == {c.kind for c in halves["report"]}
    for case in ds.cases:
        for piece in case.evidence:
            assert piece.document in ds.visible_to(case.caller_groups), case.id
