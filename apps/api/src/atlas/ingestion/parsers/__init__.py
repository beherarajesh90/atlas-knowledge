"""File validation and text extraction.

Uploads are untrusted. A file's type is decided from its extension and confirmed by its content
(magic bytes, a well-formed zip with the right parts, readable text), never from the browser's
Content-Type. Parsers run with hard limits on pages, rows, expanded size and extracted text so a
small file cannot exhaust the worker.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePath

from atlas.ingestion.parsers.base import (
    MAX_COLUMNS,
    MAX_EXPANDED_BYTES,
    MAX_PAGES,
    MAX_SHEET_ROWS,
    MAX_TEXT_CHARS,
    PARSER_VERSION,
    ParseError,
    Section,
    decode_text,
    has_text_bom,
    looks_binary,
    safe_filename,
)
from atlas.ingestion.parsers.html import html_title, parse_eml, parse_html
from atlas.ingestion.parsers.office import (
    DOCX_MIME,
    PPTX_MIME,
    XLSX_MIME,
    check_office,
    parse_docx,
    parse_pptx,
    parse_xlsx,
)
from atlas.ingestion.parsers.pdf import parse_pdf
from atlas.ingestion.parsers.text import parse_csv, parse_json, parse_markdown, parse_plain

__all__ = [
    "MAX_COLUMNS",
    "MAX_EXPANDED_BYTES",
    "MAX_PAGES",
    "MAX_SHEET_ROWS",
    "MAX_TEXT_CHARS",
    "PARSER_VERSION",
    "SUPPORTED_EXTENSIONS",
    "ParseError",
    "Section",
    "detect_mime",
    "html_title",
    "locator_label",
    "parse",
    "safe_filename",
]

SOURCE_MIME = "text/x-source"
_CODE = (
    ".py .js .ts .tsx .jsx .java .go .rs .c .h .cpp .cs .rb .php .sh .sql .yaml .yml .toml .ini"
    " .xml .log"
).split()


@dataclass(frozen=True)
class Kind:
    mime: str
    label: str  # what a position in this file is called in a citation
    check: Callable[[bytes], None]


def _text_check(allow_cp1252: bool = False) -> Callable[[bytes], None]:
    def check(data: bytes) -> None:
        if not has_text_bom(data) and looks_binary(data):
            raise ParseError("content_mismatch", "The file is not text.")
        decode_text(data, allow_cp1252=allow_cp1252)

    return check


def _pdf_check(data: bytes) -> None:
    if not data.startswith(b"%PDF-"):
        raise ParseError("content_mismatch", "The file is not a valid PDF.")


def _office_check(mime: str) -> Callable[[bytes], None]:
    return lambda data: check_office(mime, data)


def _page_check(data: bytes) -> None:
    if looks_binary(data):
        raise ParseError("content_mismatch", "The file is not a web page.")


_EMAIL_HEADER = re.compile(
    rb"^(from|to|subject|date|message-id|received|mime-version):", re.I | re.M
)


def _email_check(data: bytes) -> None:
    if looks_binary(data) or not _EMAIL_HEADER.search(data[:4096]):
        raise ParseError("content_mismatch", "The file is not an email message.")


_KINDS: dict[str, Kind] = {
    ".md": Kind("text/markdown", "section", _text_check()),
    ".txt": Kind("text/plain", "section", _text_check()),
    ".pdf": Kind("application/pdf", "page", _pdf_check),
    ".docx": Kind(DOCX_MIME, "section", _office_check(DOCX_MIME)),
    ".xlsx": Kind(XLSX_MIME, "sheet", _office_check(XLSX_MIME)),
    ".pptx": Kind(PPTX_MIME, "slide", _office_check(PPTX_MIME)),
    ".csv": Kind("text/csv", "table", _text_check(allow_cp1252=True)),
    ".json": Kind("application/json", "section", _text_check()),
    ".html": Kind("text/html", "section", _page_check),
    ".htm": Kind("text/html", "section", _page_check),
    ".eml": Kind("message/rfc822", "email", _email_check),
    **{ext: Kind(SOURCE_MIME, "file", _text_check()) for ext in _CODE},
}
SUPPORTED_EXTENSIONS = sorted(_KINDS)

_REFUSED = {
    **dict.fromkeys(
        (".doc", ".xls", ".ppt"),
        "Old Office files are not supported. Save the file as .docx, .xlsx or .pptx.",
    ),
    **dict.fromkeys((".xlsm", ".docm", ".pptm"), "Files with macros are not supported."),
    **dict.fromkeys(
        (".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".bz2", ".xz"),
        "Archives are not supported. Upload the files inside it.",
    ),
    **dict.fromkeys(
        (".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp"),
        "Images are not supported yet.",
    ),
}


def locator_label(mime: str) -> str:
    """What a position (the page number) is called for this kind of file."""
    for kind in _KINDS.values():
        if kind.mime == mime:
            return kind.label
    return "section"


def detect_mime(filename: str, data: bytes) -> str:
    """Return the mime type for an allowed upload, or raise ParseError."""
    ext = PurePath(filename).suffix.lower()
    kind = _KINDS.get(ext)
    if kind is None:
        raise ParseError(
            "unsupported_type",
            _REFUSED.get(ext)
            or "Supported types are PDF, Word, Excel, PowerPoint, HTML, Markdown, text, CSV, "
            "JSON, email (.eml) and common source files.",
        )
    if not data:
        raise ParseError("empty_file", "The file is empty.")
    kind.check(data)
    return kind.mime


def parse(mime: str, data: bytes, filename: str | None = None) -> list[Section]:
    sections = _extract(mime, data, filename)
    sections = [Section(s.text.strip(), s.heading, s.page) for s in sections if s.text.strip()]
    if not sections:
        raise ParseError("no_text", "No readable text was found (scanned files are not supported).")
    if sum(len(s.text) for s in sections) > MAX_TEXT_CHARS:
        raise ParseError("too_much_text", "The file contains too much text.")
    return sections


def _extract(mime: str, data: bytes, filename: str | None) -> list[Section]:
    if mime == "application/pdf":
        return parse_pdf(data)
    if mime == DOCX_MIME:
        return parse_docx(data)
    if mime == XLSX_MIME:
        return parse_xlsx(data)
    if mime == PPTX_MIME:
        return parse_pptx(data)
    if mime == "text/markdown":
        return parse_markdown(data)
    if mime == "text/csv":
        return parse_csv(data)
    if mime == "application/json":
        return parse_json(data)
    if mime == "text/html":
        return parse_html(data)
    if mime == "message/rfc822":
        return parse_eml(data)
    if mime == SOURCE_MIME:
        return parse_plain(data, safe_filename(filename) if filename else None)
    return parse_plain(data)
