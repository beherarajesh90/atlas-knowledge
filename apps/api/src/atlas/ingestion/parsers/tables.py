"""The rows of a spreadsheet as cells, so the source viewer can draw a table.

The passages of a spreadsheet are sentences, which suit search. These rows come from the same
readers, so their numbers are the ones the passages use.
"""

from collections.abc import Iterable
from typing import Any

from atlas.ingestion.parsers.base import ParseError, column_name, numbered_rows
from atlas.ingestion.parsers.office import XLSX_MIME, visible_sheets
from atlas.ingestion.parsers.text import csv_rows

TABLE_MIMES = frozenset({XLSX_MIME, "text/csv"})
# Past these the file is left without a table and is shown as text.
MAX_CELLS = 200_000
MAX_CHARS = 4_000_000


def tables_of(mime: str, data: bytes) -> list[dict[str, Any]]:
    """One entry per visible sheet: its name, column names and `[row number, cells]` rows."""
    if mime not in TABLE_MIMES:
        return []
    try:
        sheets = visible_sheets(data) if mime == XLSX_MIME else iter([("Table", csv_rows(data))])
        return _collect(sheets)
    except ParseError:
        raise
    except Exception as exc:  # openpyxl and csv raise many types for damaged files
        raise ParseError("corrupt_file", "The rows could not be read.") from exc


def _collect(sheets: Iterable[tuple[str, Iterable[list[str]]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cells = chars = 0
    for name, rows in sheets:
        numbered = numbered_rows(rows)
        head = next(numbered, None)
        if head is None:
            continue
        header = head[1]
        kept: list[tuple[int, list[str]]] = []
        for number, row in numbered:
            cells += len(row)
            chars += sum(map(len, row))
            if cells > MAX_CELLS or chars > MAX_CHARS:
                return out
            kept.append((number, row))
        # Rows are padded to the width of the sheet; columns empty from top to bottom are dropped.
        width = max(
            (i + 1 for row in [header, *(r for _, r in kept)] for i, c in enumerate(row) if c),
            default=0,
        )
        out.append(
            {
                "name": name,
                "columns": [
                    (header[i] if i < len(header) else "") or column_name(i) for i in range(width)
                ],
                "rows": [[number, (row + [""] * width)[:width]] for number, row in kept],
            }
        )
    return out
