"""Finding the pictures a vision model may describe: image files and pictures on PDF pages."""

import io

import pytest

pytest.importorskip("pypdfium2")
from PIL import Image  # noqa: E402

from atlas.ingestion.parsers import ParseError, pictures_of  # noqa: E402
from atlas.ingestion.parsers.base import MAX_PICTURES, PICTURE_LONG_SIDE  # noqa: E402
from test_ocr import SENTENCE, encode, scan_pdf, text_image  # noqa: E402
from test_parsing import minimal_pdf  # noqa: E402


def chart(seed: int = 0, size: tuple[int, int] = (400, 300)) -> Image.Image:
    """Something that is not blank, and different for each seed."""
    im = Image.new("RGB", size, "white")
    px = im.load()
    for x in range(size[0]):
        for y in range(size[1]):
            if (x // 40 + y // 30 + seed) % 3 == 0:
                px[x, y] = (30 * (seed % 8), 90, 200)
    return im


def pdf_with_picture(text: str, im: Image.Image) -> bytes:
    """A text page with a picture over it, which is what a figure in a report looks like."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=io.BytesIO(minimal_pdf(text)))
    over = PdfReader(io.BytesIO(scan_pdf([im]))).pages[0]
    writer.pages[0].merge_page(over)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_an_image_file_comes_back_as_one_clean_png() -> None:
    pictures, notes = pictures_of("image/png", encode(chart(), "PNG"))
    assert notes == [] and len(pictures) == 1 and pictures[0].page is None
    with Image.open(io.BytesIO(pictures[0].png)) as im:
        assert im.format == "PNG" and im.size == (400, 300)


def test_a_big_image_is_shrunk_to_the_vision_size() -> None:
    pictures, _ = pictures_of("image/png", encode(chart(size=(4000, 3000)), "PNG"))
    with Image.open(io.BytesIO(pictures[0].png)) as im:
        assert max(im.size) == PICTURE_LONG_SIDE


def test_metadata_does_not_leave_the_container() -> None:
    exif = Image.Exif()
    exif[0x010E] = "SECRETCAMERA-4711"
    pictures, _ = pictures_of("image/jpeg", encode(chart(), "JPEG", exif=exif))
    assert b"SECRETCAMERA" not in pictures[0].png
    with Image.open(io.BytesIO(pictures[0].png)) as im:
        assert not im.getexif() and not im.info.get("icc_profile")


def test_icons_and_logos_are_skipped() -> None:
    assert pictures_of("image/png", encode(chart(size=(100, 100)), "PNG")) == ([], [])


def test_a_tiff_gives_one_picture_per_frame_up_to_the_limit() -> None:
    frames = [chart(seed) for seed in range(MAX_PICTURES + 3)]
    buf = io.BytesIO()
    frames[0].save(buf, "TIFF", save_all=True, append_images=frames[1:])
    pictures, notes = pictures_of("image/tiff", buf.getvalue())
    assert len(pictures) == MAX_PICTURES
    assert [p.page for p in pictures] == list(range(1, MAX_PICTURES + 1))
    assert notes == ["3 more pictures were not described (the limit is 10 per file)."]


def test_the_same_picture_twice_is_described_once() -> None:
    frames = [chart(1), chart(1), chart(2)]
    buf = io.BytesIO()
    frames[0].save(buf, "TIFF", save_all=True, append_images=frames[1:])
    pictures, _ = pictures_of("image/tiff", buf.getvalue())
    assert len(pictures) == 2


def test_a_picture_on_a_pdf_page_is_found_with_its_page_number() -> None:
    pdf = pdf_with_picture("Revenue by quarter is shown in the figure below.", chart(3))
    pictures, notes = pictures_of("application/pdf", pdf)
    assert notes == [] and [p.page for p in pictures] == [1]


def test_scanned_pages_are_left_to_text_recognition() -> None:
    assert pictures_of("application/pdf", scan_pdf([text_image([SENTENCE])])) == ([], [])


def test_a_pdf_without_pictures_has_none() -> None:
    assert pictures_of("application/pdf", minimal_pdf("Only words here, nothing else at all.")) == (
        [],
        [],
    )


def test_other_kinds_of_file_have_none() -> None:
    assert pictures_of("text/markdown", b"# Title\n\nWords.\n") == ([], [])


def test_hostile_images_are_refused_like_they_are_for_recognition() -> None:
    huge = encode(Image.new("L", (7000, 6000), 255), "PNG")
    with pytest.raises(ParseError) as exc:
        pictures_of("image/png", huge)
    assert exc.value.code == "image_too_large"
    with pytest.raises(ParseError) as exc:
        pictures_of("image/png", encode(chart(), "PNG")[:200])
    assert exc.value.code == "corrupt_file"


def test_a_huge_picture_inside_a_pdf_is_refused_before_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import atlas.ingestion.parsers.pictures as module

    decoded: list[int] = []
    real = module._encode
    monkeypatch.setattr(module, "_encode", lambda im: decoded.append(1) or real(im))
    huge = Image.new("L", (7000, 6000), 255)  # 42 megapixels, a few KB inside the PDF
    pdf = pdf_with_picture("A page with an enormous picture on it, for the test.", huge)
    assert pictures_of("application/pdf", pdf) == ([], []) and decoded == []


def test_pictures_past_the_limit_are_counted_and_not_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import atlas.ingestion.parsers.pictures as module

    decoded: list[int] = []
    real = module._encode
    monkeypatch.setattr(module, "_encode", lambda im: decoded.append(1) or real(im))
    frames = [chart(seed) for seed in range(MAX_PICTURES + 4)]
    buf = io.BytesIO()
    frames[0].save(buf, "TIFF", save_all=True, append_images=frames[1:])
    pictures, notes = pictures_of("image/tiff", buf.getvalue())
    assert len(pictures) == MAX_PICTURES and len(decoded) == MAX_PICTURES
    assert notes == ["4 more pictures were not described (the limit is 10 per file)."]
