"""PDF text extraction."""

import io

from atlas.ingestion.parsers.base import MAX_PAGES, ParseError, Section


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
        return [Section(t, None, i + 1) for i, t in enumerate(texts)], texts
    except ParseError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise ParseError("corrupt_file", "The PDF could not be read.") from exc
