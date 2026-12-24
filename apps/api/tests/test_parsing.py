import io
import uuid
import zipfile

import pytest
from docx import Document

from atlas.ingestion.chunking import MAX_CHARS, chunk_id, chunk_sections
from atlas.ingestion.parsers import (
    MAX_EXPANDED_BYTES,
    ParseError,
    Section,
    detect_mime,
    parse,
    safe_filename,
)


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with real text, small enough to build by hand."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def docx_bytes(heading: str, body: str) -> bytes:
    d = Document()
    d.add_heading(heading, level=1)
    d.add_paragraph(body)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_markdown_keeps_heading_path() -> None:
    md = b"# Leave\n\nIntro.\n\n## Sick leave\n\nTen days.\n\n```\n# not a heading\n```\n"
    sections = parse(detect_mime("p.md", md), md)
    assert [s.heading for s in sections] == ["Leave", "Leave > Sick leave"]
    assert "not a heading" in sections[1].text


def test_pdf_text_and_page_number() -> None:
    data = minimal_pdf("Quarterly budget review")
    sections = parse(detect_mime("b.pdf", data), data)
    assert "Quarterly budget review" in sections[0].text and sections[0].page == 1


def test_docx_headings_and_body() -> None:
    data = docx_bytes("Security", "Rotate keys every 90 days.")
    sections = parse(detect_mime("s.docx", data), data)
    assert sections[0].heading == "Security" and "90 days" in sections[0].text


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("a.exe", b"MZ", "unsupported_type"),
        ("a.pdf", b"not a pdf", "content_mismatch"),
        ("a.docx", b"not a zip", "content_mismatch"),
        ("a.txt", b"\x00\x01\x02 binary", "content_mismatch"),
        ("a.txt", b"caf\xe9", "content_mismatch"),
        ("a.txt", b"", "empty_file"),
    ],
)
def test_upload_validation_rejects_by_content(name: str, data: bytes, code: str) -> None:
    with pytest.raises(ParseError) as exc:
        detect_mime(name, data)
    assert exc.value.code == code


def test_corrupt_pdf_and_scanned_pdf_are_permanent_failures() -> None:
    with pytest.raises(ParseError) as exc:
        parse("application/pdf", b"%PDF-1.4 garbage")
    assert exc.value.code == "corrupt_file"
    with pytest.raises(ParseError) as exc2:
        parse("text/plain", b"   \n  ")
    assert exc2.value.code == "no_text"


def test_zip_bomb_is_refused_before_parsing() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * (MAX_EXPANDED_BYTES + 1))
    data = buf.getvalue()
    assert len(data) < 1_000_000  # tiny on the wire, huge when expanded
    with pytest.raises(ParseError) as exc:
        parse("application/vnd.openxmlformats-officedocument.wordprocessingml.document", data)
    assert exc.value.code == "too_large_expanded"


def test_filenames_are_sanitised() -> None:
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\temp\\r<>esume?.pdf") == "r__esume_.pdf"
    assert safe_filename("") == "upload"


def test_chunks_respect_budget_keep_metadata_and_have_stable_ids() -> None:
    para = "Sentence number {i} explains the policy in some detail. "
    text = "\n\n".join("".join(para.format(i=i * 10 + j) for j in range(8)) for i in range(10))
    chunks = chunk_sections([Section(text, "Policy > Leave", 3)])
    assert len(chunks) > 3
    assert all(len(c.text) <= MAX_CHARS + 160 for c in chunks)
    assert {c.section for c in chunks} == {"Policy > Leave"} and {c.page for c in chunks} == {3}
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    # Consecutive chunks share a little text so a cut sentence stays findable.
    assert chunks[0].text[-40:].split()[-1] in chunks[1].text
    v = uuid.uuid4()
    assert chunk_id(v, 2, "a") == chunk_id(v, 2, "a")
    assert chunk_id(v, 2, "a") != chunk_id(v, 3, "a") != chunk_id(v, 3, "b")


def test_one_giant_unbroken_line_is_still_split() -> None:
    chunks = chunk_sections([Section("x" * 5000)])
    assert len(chunks) >= 4 and all(len(c.text) <= MAX_CHARS + 160 for c in chunks)
