"""PDF text extraction.

A PDF has no notion of a header, a footer or a table, only text at positions, so two things are
read from the lines of text. A line repeated at the top or bottom of most pages is kept once. A run
of lines that each hold several numbers is taken to be a table: it is cut into blocks small enough
for one passage, each starting with the line that was above the table, including on later pages.
"""

import io
import math
import re
from collections import Counter

from atlas.ingestion.parsers.base import MAX_PAGES, ParseError, Section

EDGE_LINES = 2  # how far from the top or bottom a running header or footer can be
MIN_PAGES = 3  # with fewer pages, a repeated line may well be content
MIN_ROWS = 5
MAX_ROW_CHARS = 200
BLOCK_CHARS = 1100  # under the chunker's limit, so a block stays one passage
_NUMBER = re.compile(r"^[(+-]?[€$£]?\d[\d.,:/]*[%)]?$")


def _masked(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()))


def _without_running_lines(pages: list[list[str]]) -> list[list[str]]:
    if len(pages) < MIN_PAGES:
        return pages

    def edges(lines: list[str]) -> set[int]:
        return {
            *range(min(EDGE_LINES, len(lines))),
            *range(max(len(lines) - EDGE_LINES, 0), len(lines)),
        }

    seen = Counter(m for lines in pages for m in {_masked(lines[i]) for i in edges(lines)})
    needed = max(MIN_PAGES, math.ceil(0.6 * len(pages)))
    running = {line for line, n in seen.items() if n >= needed and line}
    # One copy stays, so nothing a document says disappears altogether: the first of a header and
    # the last of a footer, which also keeps both out of the middle of a table that runs on.
    where: dict[str, list[tuple[int, int]]] = {}
    for number, lines in enumerate(pages):
        for i in sorted(edges(lines)):
            if (masked := _masked(lines[i])) in running:
                where.setdefault(masked, []).append((number, i))
    dropped: set[tuple[int, int]] = set()
    for copies in where.values():
        number, i = copies[0]
        keep = copies[0] if i < EDGE_LINES else copies[-1]
        dropped.update(c for c in copies if c != keep)
    return [
        [line for i, line in enumerate(lines) if (number, i) not in dropped]
        for number, lines in enumerate(pages)
    ]


def _is_row(line: str) -> bool:
    cells = line.replace("|", " ").split()
    return len(line) <= MAX_ROW_CHARS and sum(bool(_NUMBER.match(c)) for c in cells) >= 2


def _runs(lines: list[str]) -> list[tuple[bool, list[str]]]:
    """The page as prose and table runs, in order."""
    out: list[tuple[bool, list[str]]] = []
    for line in lines:
        row = _is_row(line)
        if out and out[-1][0] == row:
            out[-1][1].append(line)
        else:
            out.append((row, [line]))
    return out


def layout(texts: list[str]) -> list[Section]:
    pages = _without_running_lines([[ln for ln in t.splitlines() if ln.strip()] for t in texts])
    sections: list[Section] = []
    carried: str | None = None  # column names of a table that ran to the end of a page
    for number, lines in enumerate(pages, start=1):
        prose: list[str] = []
        runs = _runs(lines)
        ends_in_table = None
        for position, (is_table, run) in enumerate(runs):
            continues = is_table and position == 0 and carried is not None
            if not is_table or (len(run) < MIN_ROWS and not continues):
                prose += run
                continue
            if continues:
                heading = carried
            else:
                heading = prose.pop() if prose and len(prose[-1]) <= MAX_ROW_CHARS else None
            if prose:
                sections.append(Section("\n".join(prose), None, number))
                prose = []
            sections += _blocks(heading, run, number)
            if position == len(runs) - 1:
                ends_in_table = heading
        carried = ends_in_table
        if prose or not lines:
            sections.append(Section("\n".join(prose), None, number))
    return sections


def _blocks(heading: str | None, rows: list[str], page: int) -> list[Section]:
    head = [heading] if heading else []
    blocks: list[list[str]] = [list(head)]
    for row in rows:
        if len(blocks[-1]) > len(head) and len("\n".join([*blocks[-1], row])) > BLOCK_CHARS:
            blocks.append(list(head))
        blocks[-1].append(row)
    return [Section("\n".join(b), None, page) for b in blocks]


def parse_pdf(data: bytes) -> list[Section]:
    """The text layer of every page. Scanned pages come back empty; see `pdf_text_pass`."""
    return _read(data)[0]


def pdf_text_pass(data: bytes) -> tuple[list[Section], list[int]]:
    """The text layer of every page, and the 1-based pages that look like scans."""
    from atlas.ingestion.parsers.ocr import scanned_pages

    sections, texts = _read(data)
    return sections, scanned_pages(data, texts)


def _read(data: bytes) -> tuple[list[Section], list[str]]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ParseError("encrypted", "Password-protected PDFs are not supported.")
        if len(reader.pages) > MAX_PAGES:
            raise ParseError("too_many_pages", f"PDFs are limited to {MAX_PAGES} pages.")
        texts = [p.extract_text() or "" for p in reader.pages]
        return layout(texts), texts
    except ParseError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise ParseError("corrupt_file", "The PDF could not be read.") from exc
