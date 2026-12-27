"""Shared types, limits and helpers for the file parsers.

Uploads are untrusted. Every parser raises `ParseError` for a problem that retrying will not fix,
and the limits below apply to every format so a small file cannot exhaust the worker.
"""

import codecs
import datetime
import io
import re
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePath

PARSER_VERSION = "parsers-4"
MAX_PAGES = 500
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 10_000
MAX_TEXT_CHARS = 5_000_000
MAX_SHEET_ROWS = 50_000
MAX_COLUMNS = 200
# Sections stay under the chunk size so a group of table rows becomes one passage.
SECTION_BUDGET = 1000

# Text recognition (images and scanned pages). See docs/design/0.2.1-images-and-scans.md.
MAX_OCR_PAGES = 50
MAX_IMAGE_FRAMES = 20
MAX_IMAGE_PIXELS = 40_000_000
OCR_BATCH = 5
OCR_MIN_CONFIDENCE = 0.5
OCR_LONG_SIDE = 3000
OCR_DPI = 200
SCAN_MAX_TEXT_CHARS = 20
SCAN_MIN_IMAGE_COVERAGE = 0.5
# Pictures that a vision model may describe (version 0.2.2).
MAX_PICTURES = 10
MIN_PICTURE_PX = 150  # icons, bullets and logos are smaller
MIN_PICTURE_PAGE_SHARE = 0.04  # of the page area, for a picture on a PDF page
PICTURE_LONG_SIDE = 1568
MAX_PICTURE_BYTES = 12 * 1024 * 1024  # all pictures of one file together, before base64


class ParseError(Exception):
    """A permanent failure: retrying the same file will not help."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Section:
    text: str
    heading: str | None = None
    page: int | None = None
    # How the text was obtained. None means it was read directly from the file; "ocr" means it
    # was recognised from pixels and may contain mistakes.
    extraction: str | None = None


def describe_pages(pages: Iterable[int]) -> str:
    """[1, 2, 3, 7, 9, 10] -> "1 to 3, 7, 9 to 10"."""
    ordered = sorted(set(pages))
    runs: list[tuple[int, int]] = []
    for p in ordered:
        if runs and p == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], p)
        else:
            runs.append((p, p))
    return ", ".join(str(a) if a == b else f"{a} to {b}" for a, b in runs)


def safe_filename(name: str) -> str:
    base = PurePath(name.replace("\\", "/")).name
    cleaned = re.sub(r"[^\w.\- ]", "_", base).strip(" .")
    return (cleaned or "upload")[:200]


def looks_binary(data: bytes) -> bool:
    """True when the start of the file holds NUL bytes or many control characters."""
    head = data[:8192]
    if b"\x00" in head:
        return True
    odd = sum(1 for b in head if b < 9 or 13 < b < 32)
    return len(head) > 0 and odd / len(head) > 0.02


def has_text_bom(data: bytes) -> bool:
    return data.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))


def decode_text(data: bytes, *, allow_cp1252: bool = False) -> str:
    """UTF-8 (with or without a byte order mark) or UTF-16 with a byte order mark.

    CSV files saved from Excel on Windows are often Windows-1252, so that format may ask for it
    as a last resort.
    """
    try:
        if data.startswith(codecs.BOM_UTF8):
            return data[3:].decode("utf-8")
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return data.decode("utf-16")
        return data.decode("utf-8")
    except UnicodeError as exc:
        if allow_cp1252:
            return data.decode("cp1252", errors="replace")
        raise ParseError("content_mismatch", "Text files must be UTF-8 or UTF-16.") from exc


def zip_names(data: bytes, kind: str) -> set[str]:
    """Read the zip directory and refuse bombs before any XML is opened."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ParseError("too_large_expanded", "The file contains too many parts.")
            if sum(i.file_size for i in infos) > MAX_EXPANDED_BYTES:
                raise ParseError("too_large_expanded", "The file expands to too much data.")
            return {i.filename for i in infos}
    except zipfile.BadZipFile as exc:
        raise ParseError("corrupt_file", f"The {kind} could not be read.") from exc


def cell_text(value: object) -> str:
    """Render one table cell as short plain text."""
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat().removesuffix("T00:00:00")
    return " ".join(str(value).split())


def column_name(index: int) -> str:
    """A, B, ... Z, AA ... for columns with no header."""
    name = ""
    n = index + 1
    while n:
        n, r = divmod(n - 1, 26)
        name = chr(65 + r) + name
    return name


def numbered_rows(
    rows: Iterable[list[str]], first_row_number: int = 1
) -> Iterator[tuple[int, list[str]]]:
    """The rows that hold something, each with its number in the file."""
    for number, row in enumerate(rows, start=first_row_number):
        if not any(row):
            continue
        if len(row) > MAX_COLUMNS:
            raise ParseError("too_many_columns", f"Tables are limited to {MAX_COLUMNS} columns.")
        yield number, row


def table_sections(
    heading: str, rows: Iterable[list[str]], *, first_row_number: int = 1
) -> Iterator[Section]:
    """Turn table rows into sections of "Row 5: Region: West; Revenue: 40k." sentences.

    The first non-empty row is the header and is repeated in every section's wording through
    the column names, so a single passage still says what each value is. Rows are grouped so
    each section stays under the chunk size.
    """
    header: list[str] | None = None
    batch: list[str] = []
    size = 0
    start = end = first_row_number
    n_rows = 0

    def flush() -> Section | None:
        nonlocal batch, size
        if not batch:
            return None
        sec = Section("\n".join(batch), f"{heading} (rows {start}-{end})")
        batch, size = [], 0
        return sec

    for row_number, row in numbered_rows(rows, first_row_number):
        if header is None:
            header = [c or column_name(i) for i, c in enumerate(row)]
            continue
        n_rows += 1
        if n_rows > MAX_SHEET_ROWS:
            raise ParseError("too_many_rows", f"Tables are limited to {MAX_SHEET_ROWS} rows.")
        pairs = [
            f"{header[i] if i < len(header) else column_name(i)}: {c}"
            for i, c in enumerate(row)
            if c
        ]
        sentence = f"Row {row_number}: " + "; ".join(pairs) + "."
        if batch and size + len(sentence) > SECTION_BUDGET:
            sec = flush()
            if sec:
                yield sec
        if not batch:
            start = row_number
        end = row_number
        batch.append(sentence)
        size += len(sentence) + 1
    sec = flush()
    if sec:
        yield sec
