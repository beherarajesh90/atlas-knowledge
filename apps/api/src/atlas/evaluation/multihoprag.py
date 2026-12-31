"""Turn the MultiHopRAG download into an evaluation dataset.

The articles are not in this repository. Put `corpus.json` and `MultiHopRAG.json` from
https://huggingface.co/datasets/yixuantt/MultiHopRAG in a folder outside it, then:

python -m atlas.evaluation.multihoprag <that folder> <output folder>
"""

import argparse
import json
import re
from pathlib import Path

# File names become document titles, which the reranker reads; long ones break Windows paths.
TITLE_CHARS = 90


def _name(title: str, taken: set[str]) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
    stem = " ".join(stem.split())[:TITLE_CHARS].rstrip(" .") or "article"
    name, n = f"{stem}.txt", 2
    while name.casefold() in taken:
        name, n = f"{stem} ({n}).txt", n + 1
    taken.add(name.casefold())
    return name


def convert(source: Path, out: Path) -> tuple[int, int]:
    """Write `out` in the layout `load_dataset` reads; returns (documents, cases)."""
    articles = json.loads((source / "corpus.json").read_text(encoding="utf-8"))
    queries = json.loads((source / "MultiHopRAG.json").read_text(encoding="utf-8"))
    (out / "corpus").mkdir(parents=True, exist_ok=True)
    names: dict[str, str] = {}  # url -> file name
    taken: set[str] = set()
    documents = {}
    for article in articles:
        name = names[article["url"]] = _name(article["title"], taken)
        # A news page shows these, and many questions name the publication.
        header = (
            f"{article['title']}\n\nSource: {article['source']}. "
            f"Published: {article['published_at'][:10]}. Category: {article['category']}."
        )
        (out / "corpus" / name).write_text(
            f"{header}\n\n{article['body']}\n", encoding="utf-8", newline="\n"
        )
        # The set has no permissions, so everyone reads everything: it can't show a leak.
        documents[name] = {
            "department": article["category"],
            "allowed_groups": ["everyone"],
            "status": "current",
        }
    (out / "corpus.json").write_text(
        json.dumps(documents, indent=1) + "\n", encoding="utf-8", newline="\n"
    )

    # Every second question of each type goes to the report half, so that half stays unseen
    # while settings are tried on the other.
    seen: dict[str, int] = {}
    with (out / "cases.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for number, query in enumerate(queries):
            kind = query["question_type"]
            seen[kind] = seen.get(kind, 0) + 1
            evidence = [
                {"document": names[e["url"]], "contains": [e["fact"]]}
                for e in query["evidence_list"]
            ]
            case = {
                "id": f"q{number:04d}",
                "kind": kind,
                "question": query["query"],
                "split": "calibration" if seen[kind] % 2 else "report",
                "caller_groups": ["everyone"],
                "relevant_documents": sorted({names[e["url"]] for e in query["evidence_list"]}),
                "evidence": evidence,
                "expected_answer": query["answer"],
                "should_abstain": kind == "null_query",
            }
            f.write(json.dumps(case) + "\n")
    return len(documents), len(queries)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path, help="folder with corpus.json and MultiHopRAG.json")
    p.add_argument("out", type=Path, help="dataset folder to write, for example multihoprag-v1")
    args = p.parse_args()
    documents, cases = convert(args.source, args.out)
    print(f"{documents} documents, {cases} cases")


if __name__ == "__main__":
    main()
