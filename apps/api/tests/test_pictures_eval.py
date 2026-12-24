"""The pictures-v1 dataset loads, and recognition reads what its README says it reads."""

from pathlib import Path

import pytest

pytest.importorskip("rapidocr")

from atlas.evaluation.dataset import load_dataset  # noqa: E402
from atlas.ingestion.parsers import detect_mime, parse, pictures_of  # noqa: E402

ROOT = Path(__file__).resolve().parents[3] / "evals" / "datasets" / "pictures-v1"


def read(name: str) -> str:
    data = (ROOT / "corpus" / name).read_bytes()
    return " ".join(s.text for s in parse(detect_mime(name, data), data, name))


def test_the_dataset_loads_with_a_question_that_has_no_answer() -> None:
    ds = load_dataset(ROOT)
    assert len(ds.cases) == 5 and sum(c.should_abstain for c in ds.cases) == 1


def test_recognition_reads_the_labels_but_not_the_readings() -> None:
    chart = read("revenue-by-quarter.png")
    assert all(x in chart for x in ("Q1", "Q4", "24")) and "grew" not in chart.lower()
    assert "Finance" in read("purchase-flow.png")
    assert read("site-photo.jpg").strip() == "IMG_2041"
    assert "Oslo" in read("headcount-by-site.png")


@pytest.mark.parametrize(
    "name",
    ["revenue-by-quarter.png", "purchase-flow.png", "site-photo.jpg", "headcount-by-site.png"],
)
def test_every_picture_is_large_enough_to_be_described(name: str) -> None:
    data = (ROOT / "corpus" / name).read_bytes()
    pictures, notes = pictures_of(detect_mime(name, data), data)
    assert len(pictures) == 1 and notes == []
