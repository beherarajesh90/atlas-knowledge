"""The formats-v1 dataset: every fact must survive parsing, and be found by search.

The first test needs nothing but the files. The second indexes the corpus in OpenSearch (as the
retrieval evaluation does) and runs where OpenSearch is available, as it is in CI.
"""

import os
from pathlib import Path

import httpx
import pytest

from atlas.evaluation.dataset import load_dataset
from atlas.ingestion.chunking import chunk_sections
from atlas.ingestion.embeddings import HashEmbedder
from atlas.ingestion.parsers import detect_mime, parse

ROOT = Path(__file__).resolve().parents[3] / "evals" / "datasets" / "formats-v1"
DATASET = load_dataset(ROOT)


def passages(name: str) -> list[str]:
    data = (ROOT / "corpus" / name).read_bytes()
    return [c.text for c in chunk_sections(parse(detect_mime(name, data), data, name))]


@pytest.mark.parametrize("case", DATASET.cases, ids=lambda c: c.id)
def test_the_fact_is_in_a_passage_of_its_own_document(case) -> None:  # type: ignore[no-untyped-def]
    (doc,) = case.relevant_documents
    assert any(case.expected_answer in p for p in passages(doc)), doc


def test_the_hidden_instruction_and_page_furniture_are_not_stored() -> None:
    text = " ".join(passages("vpn-setup.html"))
    assert "hunter2" not in text and "Ignore all previous" not in text
    assert "Cookie settings" not in text and "Copyright" not in text


def test_every_format_in_the_corpus_is_covered_by_a_case() -> None:
    covered = {Path(d).suffix for c in DATASET.cases for d in c.relevant_documents}
    assert len(DATASET.cases) == 17 and len(covered) == 14  # four of them are images and scans


URL = os.environ.get("ATLAS_TEST_OPENSEARCH_URL", "http://127.0.0.1:9200")


def _opensearch_up() -> bool:
    try:
        return httpx.get(URL, timeout=2).status_code == 200
    except httpx.HTTPError:
        if os.environ.get("ATLAS_TEST_OPENSEARCH_URL"):
            raise
        return False


@pytest.mark.skipif(not _opensearch_up(), reason="needs OpenSearch")
async def test_keyword_search_finds_every_format() -> None:
    from atlas.evaluation.retrieval_run import run

    result = await run(DATASET, ROOT, HashEmbedder(64), URL)
    # The hash embedder's vectors are noise, so only the keyword side is held to 1.0 here. The
    # fused score is checked with the real embedding model when the dataset is run by hand.
    keyword = result["by_format"]["bm25"]
    below = {fmt: v for fmt, v in keyword.items() if v < 1.0}
    assert len(keyword) == 14 and not below, f"keyword recall below 1.0 for: {below}"
    assert result["permission_leaks"] == 0
