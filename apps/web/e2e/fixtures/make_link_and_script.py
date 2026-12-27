"""Writes link-and-script.pdf: a page with a web link and two scripts, for the browser test that
checks the viewer runs and draws none of them. Run with the API's Python."""

import io
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.actions import JavaScript
from pypdf.annotations import Link

LINES = [
    "Kestrel depot notice about the loading bay.",
    "Deliveries to the loading bay end at four in the afternoon on Fridays.",
    "Read the site rules at example.invalid before unloading.",
]


def page_with_text() -> bytes:
    """The smallest PDF with those lines as real text."""
    text = "".join(
        f"BT /F1 13 Tf 72 {720 - 22 * i} Td ({line}) Tj ET\n" for i, line in enumerate(LINES)
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        " /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}endstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("ascii"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    out.write("".join(f"{o:010d} 00000 n \n" for o in offsets).encode("ascii"))
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def main() -> None:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(page_with_text())))
    writer.add_annotation(0, Link(rect=(72, 670, 400, 690), url="https://example.invalid/rules"))
    writer.add_open_action(JavaScript("app.alert('script in a PDF');"))
    with (Path(__file__).parent / "link-and-script.pdf").open("wb") as out:
        writer.write(out)


if __name__ == "__main__":
    main()
