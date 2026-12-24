"""Find pictures worth describing: image files, and pictures placed on PDF pages.

Runs in the parser container. Each picture comes back as a re-encoded PNG no larger than the
vision size, so the original file, its metadata and its colour profile never leave the container.
Pictures on pages that 0.2.1 treats as scans are left out (a scan is a photograph of text, which
recognition already read), and so are small pictures and exact repeats of one picture.
"""

import hashlib
import io
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from atlas.ingestion.parsers.base import (
    MAX_IMAGE_PIXELS,
    MAX_PICTURE_BYTES,
    MAX_PICTURES,
    MIN_PICTURE_PAGE_SHARE,
    MIN_PICTURE_PX,
    PICTURE_LONG_SIDE,
    ParseError,
)
from atlas.ingestion.parsers.ocr import IMAGE_MIMES, _imaging, image_frames


@dataclass(frozen=True)
class Picture:
    page: int | None
    png: bytes


def _encode(im: Any) -> bytes | None:
    """Upright RGB PNG, shrunk to the vision size. None when the picture is too small to matter."""
    _, ImageOps = _imaging()
    im = ImageOps.exif_transpose(im).convert("RGB")
    if min(im.size) < MIN_PICTURE_PX:
        return None
    longest = max(im.size)
    if longest > PICTURE_LONG_SIDE:
        scale = PICTURE_LONG_SIDE / longest
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


class _Collector:
    def __init__(self) -> None:
        self.pictures: list[Picture] = []
        self.seen: set[str] = set()
        self.bytes = 0
        self.over_limit = 0

    def full(self) -> bool:
        return len(self.pictures) >= MAX_PICTURES

    def skip(self) -> None:
        """Count a picture without decoding it: the limit is reached, so it will not be used."""
        self.over_limit += 1

    def add(self, page: int | None, im: Any) -> None:
        png = _encode(im)
        if png is None:
            return
        digest = hashlib.sha256(png).hexdigest()
        if digest in self.seen:
            return
        self.seen.add(digest)
        if self.full() or self.bytes + len(png) > MAX_PICTURE_BYTES:
            self.over_limit += 1
            return
        self.pictures.append(Picture(page, png))
        self.bytes += len(png)

    def notes(self) -> list[str]:
        if not self.over_limit:
            return []
        return [
            f"{self.over_limit} more pictures were not described"
            f" (the limit is {MAX_PICTURES} per file)."
        ]


def _from_image_file(data: bytes, found: _Collector) -> None:
    Image, _ = _imaging()
    frames = image_frames(data)
    try:
        with Image.open(io.BytesIO(data)) as im:
            for number in range(1, frames + 1):
                if found.full():
                    found.skip()  # not decoded: past the limit, a frame is only counted
                    continue
                im.seek(number - 1)
                found.add(number if frames > 1 else None, im)
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ParseError("corrupt_file", "The image could not be read.") from exc


def _from_pdf(data: bytes, skip_pages: Sequence[int], found: _Collector) -> None:
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
    except ImportError as exc:
        raise ParseError("ocr_unavailable", "Picture reading is not installed here.") from exc
    skip = set(skip_pages)
    try:
        pdf = pdfium.PdfDocument(data)
        try:
            for index in range(len(pdf)):
                if index + 1 in skip:
                    continue
                page = pdf[index]
                try:
                    width, height = page.get_size()
                    area = (width * height) or 1.0
                    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]):
                        bounds = getattr(obj, "get_bounds", None) or obj.get_pos
                        left, bottom, right, top = bounds()
                        if (right - left) * (top - bottom) / area < MIN_PICTURE_PAGE_SHARE:
                            continue
                        if found.full():
                            found.skip()
                            continue
                        try:
                            # The size is read from the object, so a huge picture is refused
                            # before anything is decoded.
                            info = obj.get_metadata()
                            if (
                                min(info.width, info.height) < MIN_PICTURE_PX
                                or info.width * info.height > MAX_IMAGE_PIXELS
                            ):
                                continue
                            bitmap = obj.get_bitmap()
                            try:
                                found.add(index + 1, bitmap.to_pil())
                            finally:
                                bitmap.close()
                        except pdfium.PdfiumError:
                            continue  # an odd encoding; the picture is skipped, the file is not
                finally:
                    page.close()
        finally:
            pdf.close()
    except pdfium.PdfiumError as exc:
        raise ParseError("corrupt_file", "The PDF could not be read.") from exc


def read_pictures(
    mime: str, data: bytes, scanned: Sequence[int] = ()
) -> tuple[list[Picture], list[str]]:
    """The pictures of a file that a vision model may describe, with notes about any left out."""
    found = _Collector()
    if mime in IMAGE_MIMES:
        _from_image_file(data, found)
    elif mime == "application/pdf":
        _from_pdf(data, scanned, found)
    return found.pictures, found.notes()
