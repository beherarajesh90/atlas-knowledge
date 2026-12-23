"""File validation and text extraction.

Uploads are untrusted. Type is decided from the extension and confirmed by content (magic bytes,
valid UTF-8, or a well-formed zip), never from the browser's Content-Type. Parsers run with hard
limits on pages, expanded size and extracted text so a small file cannot exhaust the worker.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePath

PARSER_VERSION = "parsers-1"
MAX_PAGES = 500
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_TEXT_CHARS = 5_000_000

MIME_BY_EXT = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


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


def safe_filename(name: str) -> str:
    base = PurePath(name.replace("\\", "/")).name
    cleaned = re.sub(r"[^\w.\- ]", "_", base).strip(" .")
    return (cleaned or "upload")[:200]


def detect_mime(filename: str, data: bytes) -> str:
    """Return the mime type for an allowed upload, or raise ParseError(unsupported_type)."""
    ext = PurePath(filename).suffix.lower()
    mime = MIME_BY_EXT.get(ext)
    if mime is None:
        raise ParseError("unsupported_type", "Supported types are PDF, DOCX, Markdown and TXT.")
    if not data:
        raise ParseError("empty_file", "The file is empty.")
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise ParseError("content_mismatch", "The file is not a valid PDF.")
    if ext == ".docx" and not zipfile.is_zipfile(io.BytesIO(data)):
        raise ParseError("content_mismatch", "The file is not a valid DOCX.")
    if ext in (".md", ".txt"):
        if b"\x00" in data[:8192]:
            raise ParseError("content_mismatch", "The file is not text.")
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ParseError("content_mismatch", "Text files must be UTF-8.") from exc
    return mime


def parse(mime: str, data: bytes) -> list[Section]:
    if mime == "application/pdf":
        sections = _parse_pdf(data)
    elif mime == MIME_BY_EXT[".docx"]:
        sections = _parse_docx(data)
    elif mime == "text/markdown":
        sections = _parse_markdown(data.decode("utf-8-sig"))
    else:
        sections = [Section(data.decode("utf-8-sig"))]
    sections = [Section(s.text.strip(), s.heading, s.page) for s in sections if s.text.strip()]
    if not sections:
        raise ParseError("no_text", "No readable text was found (scanned files are not supported).")
    if sum(len(s.text) for s in sections) > MAX_TEXT_CHARS:
        raise ParseError("too_much_text", "The file contains too much text.")
    return sections


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _parse_markdown(text: str) -> list[Section]:
    stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            sections.append(Section("\n".join(buf), " > ".join(h for _, h in stack) or None))
            buf.clear()

    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            flush()
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2)))
        else:
            buf.append(line)
    flush()
    return sections


def _parse_pdf(data: bytes) -> list[Section]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ParseError("encrypted", "Password-protected PDFs are not supported.")
        if len(reader.pages) > MAX_PAGES:
            raise ParseError("too_many_pages", f"PDFs are limited to {MAX_PAGES} pages.")
        return [Section(p.extract_text() or "", None, i + 1) for i, p in enumerate(reader.pages)]
    except ParseError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise ParseError("corrupt_file", "The PDF could not be read.") from exc


def _parse_docx(data: bytes) -> list[Section]:
    from docx import Document

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_EXPANDED_BYTES:
                raise ParseError("too_large_expanded", "The file expands to too much data.")
        doc = Document(io.BytesIO(data))
        stack: list[tuple[int, str]] = []
        sections: list[Section] = []
        buf: list[str] = []

        def flush() -> None:
            if buf:
                sections.append(Section("\n".join(buf), " > ".join(h for _, h in stack) or None))
                buf.clear()

        for p in doc.paragraphs:
            style = p.style.name if p.style is not None and p.style.name else ""
            m = re.match(r"Heading (\d)$", style)
            if m and p.text.strip():
                flush()
                level = int(m.group(1))
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, p.text.strip()))
            else:
                buf.append(p.text)
        for t in doc.tables:
            for row in t.rows:
                buf.append(" | ".join(c.text.strip() for c in row.cells))
        flush()
        return sections
    except ParseError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise ParseError("corrupt_file", "The DOCX could not be read.") from exc
