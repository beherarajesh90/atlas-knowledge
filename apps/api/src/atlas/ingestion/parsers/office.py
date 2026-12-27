"""Word, Excel and PowerPoint files (all zip containers of XML)."""

import io
import re
import zipfile
from collections.abc import Iterator

from atlas.ingestion.parsers.base import (
    ParseError,
    Section,
    cell_text,
    table_sections,
    zip_names,
)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

_REQUIRED_PART = {
    DOCX_MIME: ("DOCX", "word/document.xml"),
    XLSX_MIME: ("XLSX", "xl/workbook.xml"),
    PPTX_MIME: ("PPTX", "ppt/presentation.xml"),
}


def check_office(mime: str, data: bytes) -> None:
    """Confirm the zip really is the Office type its name claims, and is not a bomb."""
    kind, part = _REQUIRED_PART[mime]
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ParseError("content_mismatch", f"The file is not a valid {kind}.")
    names = zip_names(data, kind)
    if part not in names:
        raise ParseError("content_mismatch", f"The file is not a valid {kind}.")
    if (
        "xl/vbaProject.bin" in names
        or "ppt/vbaProject.bin" in names
        or "word/vbaProject.bin" in names
    ):
        raise ParseError("macros_not_supported", "Files with macros are not supported.")


def parse_docx(data: bytes) -> list[Section]:
    from docx import Document

    try:
        zip_names(data, "DOCX")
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
    except (zipfile.BadZipFile, KeyError, ValueError, OSError, RecursionError) as exc:
        raise ParseError("corrupt_file", "The DOCX could not be read.") from exc


def visible_sheets(data: bytes) -> Iterator[tuple[str, Iterator[list[str]]]]:
    """Each sheet a reader of the workbook would see, as its name and rows of text."""
    from openpyxl import load_workbook

    zip_names(data, "XLSX")
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            if ws.sheet_state != "visible":
                continue
            rows = ([cell_text(c) for c in row] for row in ws.iter_rows(values_only=True))
            yield f"Sheet {ws.title}", rows
    finally:
        wb.close()


def parse_xlsx(data: bytes) -> list[Section]:
    try:
        sections: list[Section] = []
        for name, rows in visible_sheets(data):
            sections.extend(table_sections(name, rows))
        return sections
    except ParseError:
        raise
    except Exception as exc:  # openpyxl raises many types for damaged files
        raise ParseError("corrupt_file", "The XLSX could not be read.") from exc


def _shape_text(shape: object, depth: int = 0) -> list[str]:
    """Text of one slide shape, including tables and grouped shapes."""
    lines: list[str] = []
    if depth > 10:
        return lines
    if getattr(shape, "has_text_frame", False):
        for para in shape.text_frame.paragraphs:  # type: ignore[attr-defined]
            t = "".join(r.text for r in para.runs).strip()
            if t:
                lines.append(t)
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:  # type: ignore[attr-defined]
            lines.append(" | ".join(c.text.strip() for c in row.cells))
    for child in getattr(shape, "shapes", []) or []:
        lines.extend(_shape_text(child, depth + 1))
    return lines


def parse_pptx(data: bytes) -> list[Section]:
    from pptx import Presentation

    try:
        zip_names(data, "PPTX")
        prs = Presentation(io.BytesIO(data))
        sections: list[Section] = []
        for number, slide in enumerate(prs.slides, 1):
            title_shape = slide.shapes.title
            title = title_shape.text_frame.text.strip() if title_shape is not None else ""
            lines: list[str] = []
            for shape in slide.shapes:
                if shape is title_shape:
                    continue
                lines.extend(_shape_text(shape))
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame
                if notes is not None and notes.text.strip():
                    lines.append("Speaker notes: " + notes.text.strip())
            body = "\n".join(lines)
            sections.append(Section(body or title, title or f"Slide {number}", number))
        return sections
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError("corrupt_file", "The PPTX could not be read.") from exc
