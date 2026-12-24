"""Text recognition for images and scanned PDF pages.

Everything here runs in the parser container (or in process for tests). The heavy libraries are
imported when first needed, so the API process never loads them. Text recognised from pixels is
marked `extraction="ocr"` because it can contain mistakes.
"""

import io
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from atlas.ingestion.parsers.base import (
    MAX_IMAGE_FRAMES,
    MAX_IMAGE_PIXELS,
    OCR_DPI,
    OCR_LONG_SIDE,
    OCR_MIN_CONFIDENCE,
    ParseError,
    Section,
    describe_pages,
)

if TYPE_CHECKING:
    from PIL import Image

IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/tiff"}
_PDF_POINTS_PER_INCH = 72
_MIN_DPI = 72
_engine: Any = None


def check_image(mime: str, data: bytes) -> None:
    """Confirm the bytes start the way the claimed image type does. No decoder runs here."""
    head = data[:16]
    ok = {
        "image/png": head.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": head.startswith(b"\xff\xd8\xff"),
        "image/webp": head[:4] == b"RIFF" and head[8:12] == b"WEBP",
        "image/tiff": head[:4] in (b"II*\x00", b"MM\x00*"),
    }[mime]
    if not ok:
        raise ParseError("content_mismatch", "The file is not a valid image of that type.")


def _imaging() -> tuple[Any, Any]:
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ParseError(
            "ocr_unavailable", "Text recognition is not installed on this server."
        ) from exc
    return Image, ImageOps


def _recogniser() -> Any:
    global _engine
    if _engine is None:
        try:
            from rapidocr import RapidOCR
        except ImportError as exc:
            raise ParseError(
                "ocr_unavailable", "Text recognition is not installed on this server."
            ) from exc
        _engine = RapidOCR(
            params={
                "Global.log_level": "critical",
                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            }
        )
    return _engine


def image_frames(data: bytes) -> int:
    """Open only the header: refuse an oversize or broken image and return its frame count."""
    Image, _ = _imaging()
    try:
        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            frames = int(getattr(im, "n_frames", 1))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ParseError("corrupt_file", "The image could not be read.") from exc
    if width * height > MAX_IMAGE_PIXELS:
        raise ParseError(
            "image_too_large",
            f"Images are limited to {MAX_IMAGE_PIXELS // 1_000_000} megapixels.",
        )
    if frames > MAX_IMAGE_FRAMES:
        raise ParseError(
            "too_many_frames", f"Images are limited to {MAX_IMAGE_FRAMES} pages, this has {frames}."
        )
    return frames


def _prepare(im: "Image.Image") -> Any:
    """Upright, RGB and no larger than the recognition size, as an array."""
    import numpy as np

    _, ImageOps = _imaging()
    im = ImageOps.exif_transpose(im)  # reads the orientation only; nothing else is kept
    im = im.convert("RGB")
    longest = max(im.size)
    if longest > OCR_LONG_SIDE:
        scale = OCR_LONG_SIDE / longest
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))))
    return np.asarray(im)


def layout(boxes: Sequence[Any], texts: Sequence[str], scores: Sequence[float]) -> str:
    """Put recognised boxes in reading order: lines top to bottom, left to right within a line,
    and a blank line where the gap between lines is clearly larger than usual."""
    items = []
    for box, text, score in zip(boxes, texts, scores, strict=True):
        if score < OCR_MIN_CONFIDENCE or not text.strip():
            continue
        ys = [float(p[1]) for p in box]
        xs = [float(p[0]) for p in box]
        items.append((sum(ys) / len(ys), max(ys) - min(ys), min(xs), text.strip()))
    if not items:
        return ""
    items.sort(key=lambda t: t[0])
    lines: list[list[tuple[float, float, float, str]]] = []
    for item in items:
        if lines:
            last = lines[-1]
            line_y = sum(i[0] for i in last) / len(last)
            line_h = max(i[1] for i in last)
            if abs(item[0] - line_y) <= 0.6 * max(line_h, item[1]):
                last.append(item)
                continue
        lines.append([item])
    heights = sorted(max(i[1] for i in line) for line in lines)
    typical = heights[len(heights) // 2] or 1.0
    out: list[str] = []
    previous_y: float | None = None
    for line in lines:
        y = sum(i[0] for i in line) / len(line)
        if previous_y is not None and y - previous_y > 1.9 * typical:
            out.append("")
        out.append(" ".join(i[3] for i in sorted(line, key=lambda t: t[2])))
        previous_y = y
    return "\n".join(out)


def recognise(image: "Image.Image") -> str:
    result = _recogniser()(_prepare(image))
    if result is None or getattr(result, "txts", None) is None:
        return ""
    return layout(result.boxes, result.txts, result.scores)


def read_image_frames(data: bytes, frames: Sequence[int]) -> list[Section]:
    Image, _ = _imaging()
    sections: list[Section] = []
    try:
        with Image.open(io.BytesIO(data)) as im:
            total = int(getattr(im, "n_frames", 1))
            for number in frames:
                if not 1 <= number <= total:
                    continue
                im.seek(number - 1)
                text = recognise(im)
                sections.append(
                    Section(text, None, number if total > 1 else None, extraction="ocr")
                )
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ParseError("corrupt_file", "The image could not be read.") from exc
    return sections


def render_dpi(width_pt: float, height_pt: float) -> int | None:
    """The largest DPI up to the default that keeps the page under the pixel cap, or None."""
    for dpi in range(OCR_DPI, _MIN_DPI - 1, -8):
        scale = dpi / _PDF_POINTS_PER_INCH
        if width_pt * scale * height_pt * scale <= MAX_IMAGE_PIXELS:
            return dpi
    return None


def read_pdf_pages(data: bytes, pages: Sequence[int]) -> tuple[list[Section], list[str]]:
    """Render and read the given 1-based pages. Returns sections and notes about pages skipped."""
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ParseError(
            "ocr_unavailable", "Text recognition is not installed on this server."
        ) from exc
    sections: list[Section] = []
    skipped: list[int] = []
    try:
        pdf = pdfium.PdfDocument(data)
        try:
            for number in pages:
                if not 1 <= number <= len(pdf):
                    continue
                page = pdf[number - 1]
                try:
                    width, height = page.get_size()
                    dpi = render_dpi(width, height)
                    if dpi is None:
                        skipped.append(number)
                        continue
                    bitmap = page.render(scale=dpi / _PDF_POINTS_PER_INCH)
                    try:
                        sections.append(
                            Section(recognise(bitmap.to_pil()), None, number, extraction="ocr")
                        )
                    finally:
                        bitmap.close()
                finally:
                    page.close()
        finally:
            pdf.close()
    except pdfium.PdfiumError as exc:
        raise ParseError("corrupt_file", "The PDF could not be read.") from exc
    notes = []
    if skipped:
        notes.append(f"Pages {describe_pages(skipped)} are too large to read and were skipped.")
    return sections, notes


def scanned_pages(data: bytes, text_by_page: Sequence[str]) -> list[int]:
    """1-based pages that look like scans: almost no text and one image over most of the page.

    The image test is what decides. A blank page, a divider or a page with only a number has no
    big image, so it is left alone. Without pypdfium2 nothing can be told apart, so nothing is
    treated as a scan and the PDF reads as it did before text recognition existed.
    """
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
    except ImportError:
        return []
    from atlas.ingestion.parsers.base import SCAN_MAX_TEXT_CHARS, SCAN_MIN_IMAGE_COVERAGE

    found: list[int] = []
    try:
        pdf = pdfium.PdfDocument(data)
        try:
            for index, text in enumerate(text_by_page):
                if len(text.strip()) >= SCAN_MAX_TEXT_CHARS:
                    continue
                page = pdf[index]
                try:
                    width, height = page.get_size()
                    area = (width * height) or 1.0
                    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]):
                        bounds = getattr(obj, "get_bounds", None) or obj.get_pos  # 5.x or 4.x
                        left, bottom, right, top = bounds()
                        if (right - left) * (top - bottom) / area >= SCAN_MIN_IMAGE_COVERAGE:
                            found.append(index + 1)
                            break
                finally:
                    page.close()
        finally:
            pdf.close()
    except pdfium.PdfiumError:
        return []
    return found
