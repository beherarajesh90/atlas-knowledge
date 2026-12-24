"""PDF text extraction."""

import io

from atlas.ingestion.parsers.base import MAX_PAGES, ParseError, Section


def parse_pdf(data: bytes) -> list[Section]:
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
