"""The MultiHopRAG converter, on invented articles (the real ones are not in the repository)."""

import json
from pathlib import Path

from atlas.evaluation.dataset import load_dataset
from atlas.evaluation.multihoprag import convert


def _article(title: str, url: str) -> dict[str, str]:
    return {
        "title": title,
        "url": url,
        "source": "The Invented Times",
        "published_at": "2023-10-01T12:00:00+00:00",
        "category": "business",
        "body": f"The body of {url}. Its profit rose by four percent.",
    }


def test_convert_writes_a_loadable_dataset(tmp_path: Path) -> None:
    source, out = tmp_path / "source", tmp_path / "multihoprag-v1"
    source.mkdir()
    # Two articles whose titles differ only in case and in characters a file name can't hold.
    articles = [_article("Profit: up?", "u/1"), _article("profit up", "u/2")]
    queries = [
        {
            # A line separator in a question must not split its line in cases.jsonl.
            "query": f"Whose profit rose,\u2028{n}?",
            "answer": "Nobody's",
            "question_type": "inference_query",
            "evidence_list": [{"url": "u/2", "fact": "Its profit rose by four percent."}],
        }
        for n in range(2)
    ]
    queries.append(
        {"query": "Who?", "answer": "?", "question_type": "null_query", "evidence_list": []}
    )
    (source / "corpus.json").write_text(json.dumps(articles), encoding="utf-8")
    (source / "MultiHopRAG.json").write_text(json.dumps(queries), encoding="utf-8")

    assert convert(source, out) == (2, 3)

    dataset = load_dataset(out)
    assert list(dataset.documents) == ["Profit up.txt", "profit up (2).txt"]
    text = (out / "corpus" / "profit up (2).txt").read_text(encoding="utf-8")
    assert text.startswith(
        "profit up\n\nSource: The Invented Times. Published: 2023-10-01. Category: business."
    )
    first, second, unanswerable = dataset.cases
    assert [first.split, second.split] == ["calibration", "report"]
    assert first.relevant_documents == ["profit up (2).txt"]
    assert first.should_abstain is False
    assert unanswerable.should_abstain is True
    assert unanswerable.relevant_documents == []
