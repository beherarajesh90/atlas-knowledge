"""Save the passages the server would make from every PDF in the datasets.

The web test apps/web/src/lib/match.corpus.test.mjs looks for each of them on its page with
PDF.js, which is how the source viewer marks a citation. Run from the repository root:

    apps/api/.venv/Scripts/python evals/viewer_passages.py
"""

import json
from pathlib import Path

from atlas.ingestion.chunking import chunk_sections
from atlas.ingestion.parsers.pdf import pdf_text_pass

ROOT = Path(__file__).parent / "datasets"
OUT = ROOT / "viewer-v1" / "passages.json"


def passages(path: Path) -> list[dict[str, object]]:
    sections, scans = pdf_text_pass(path.read_bytes())
    # Scanned pages are read by text recognition and never marked, so they aren't measured.
    kept = [s for s in sections if s.page not in scans and s.text.strip()]
    return [{"page": c.page, "text": c.text} for c in chunk_sections(kept)]


def main() -> None:
    files = sorted(ROOT.glob("*/corpus/*.pdf"), key=lambda p: p.relative_to(ROOT).as_posix())
    found = {p.relative_to(ROOT).as_posix(): passages(p) for p in files}
    OUT.write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(found)} files, {sum(map(len, found.values()))} passages")


if __name__ == "__main__":
    main()
