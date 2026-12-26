"""Running headers and footers, and tables that are longer than a passage or a page."""

from atlas.ingestion.chunking import MAX_CHARS, chunk_sections
from atlas.ingestion.parsers.pdf import layout

HEADING = "Code | Item | Monthly EUR | Months"


def _pages(count: int, rows_per_page: int = 40) -> list[str]:
    pages = []
    n = 0
    for page in range(1, count + 1):
        lines = ["Acme Ltd - Rental schedule 2025 - Internal"]
        if page == 1:
            lines += ["Rental schedule", "What can be rented and at what price.", HEADING]
        for _ in range(rows_per_page):
            lines.append(f"AC-{1000 + n} | pump | {n}.50 | {n % 60}")
            n += 1
        lines += ["Prices exclude tax.", f"Page {page}"]
        pages.append("\n".join(lines))
    return pages


def test_lines_repeated_on_the_pages_are_kept_only_once() -> None:
    text = "\n".join(s.text for s in layout(_pages(3)))
    assert text.count("Internal") == 1
    assert text.count("Prices exclude tax") == 1
    assert "Page 2" not in text
    assert "AC-1000" in text and "AC-1119" in text


def test_every_passage_of_a_table_starts_with_its_column_names() -> None:
    chunks = chunk_sections(layout(_pages(3)))
    with_rows = [c for c in chunks if "AC-1" in c.text]
    assert len(with_rows) > 3
    assert all(HEADING in c.text for c in with_rows)
    assert all(len(c.text) <= MAX_CHARS for c in with_rows)
    last = next(c for c in with_rows if "AC-1119" in c.text)
    assert last.page == 3


def test_every_row_is_kept_exactly_once() -> None:
    text = "\n".join(s.text for s in layout(_pages(3)))
    for n in range(120):
        assert text.count(f"AC-{1000 + n} ") == 1


def test_a_short_document_keeps_its_first_and_last_lines() -> None:
    pages = ["Staff guide\nOpen at 9.\nThe end", "Staff guide\nClosed on Sunday.\nThe end"]
    assert "Staff guide" in layout(pages)[0].text


def test_prose_with_a_few_numbers_is_not_taken_for_a_table() -> None:
    prose = (
        "In 2024 we had 30 offices.\nIn 2025 we opened 4 more.\n"
        "The budget rose by 12 percent.\nStaff may claim 40 EUR."
    )
    [section] = layout([prose])
    assert section.text == prose


def test_pages_that_are_all_alike_are_not_emptied() -> None:
    """Four pages with the same one line: removing it from each would leave nothing to read."""
    sections = layout(["Revenue is shown in the figure."] * 4)
    assert [s.text for s in sections if s.text] == ["Revenue is shown in the figure."]


def test_table_rows_stay_on_their_own_lines() -> None:
    chunk = next(c for c in chunk_sections(layout(_pages(3))) if "AC-1000 " in c.text)
    assert "AC-1000 | pump | 0.50 | 0\nAC-1001 | pump" in chunk.text
