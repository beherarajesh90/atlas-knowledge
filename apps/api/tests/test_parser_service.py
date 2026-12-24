"""The parser service: results match in-process parsing, errors keep their meaning, and a file
that hangs, crashes or eats memory is contained and does not affect the next file."""

import http.client
import json
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from typing import Any

import httpx
import pytest

import atlas.parser_service.server as server
from atlas.config import Settings, get_settings
from atlas.ingestion.parser_client import ParserUnavailable, parse_document
from atlas.ingestion.parsers import ParseError, parse
from atlas.ingestion.parsers.office import DOCX_MIME
from atlas.ingestion.pipeline import process_job
from helpers import make_workspace
from test_parsing import minimal_pdf

MD = (
    b"# Leave\n\nFull-time staff receive 25 days of annual leave.\n\n"
    b"# Expenses\n\nSubmit receipts.\n"
)
HTML = (
    b"<html><body><h1>Leave</h1><p>25 days of annual leave.</p><script>x()</script></body></html>"
)
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX resource limits")


@pytest.fixture
def service() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def settings_for(url: str) -> Settings:
    return get_settings().model_copy(update={"parser_mode": "service", "parser_url": url})


@pytest.mark.parametrize(
    ("mime", "data", "name"),
    [
        ("text/markdown", MD, "leave.md"),
        ("text/html", HTML, "leave.html"),
        ("application/pdf", minimal_pdf("Annual leave is 25 days."), "leave.pdf"),
    ],
)
async def test_service_gives_the_same_sections_as_in_process(
    service: str, mime: str, data: bytes, name: str
) -> None:
    got = await parse_document(settings_for(service), mime, data, name)
    assert got.sections == parse(mime, data, name) and got.sections


async def test_a_rejected_file_stays_a_permanent_error_with_its_code(service: str) -> None:
    with pytest.raises(ParseError) as exc:
        await parse_document(settings_for(service), DOCX_MIME, b"not a zip", "a.docx")
    assert exc.value.code == "corrupt_file"


async def test_an_unreachable_parser_is_transient() -> None:
    with pytest.raises(ParserUnavailable):
        await parse_document(settings_for("http://127.0.0.1:9"), "text/markdown", MD, "a.md")


async def test_a_confused_parser_is_transient(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "run_child", lambda *a, **k: (500, {"error": {"code": "oops"}}))
    with pytest.raises(ParserUnavailable):
        await parse_document(settings_for(service), "text/markdown", MD, "a.md")


async def test_a_file_that_keeps_crashing_fails_after_two_retries(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def crash(*a: Any, **k: Any) -> tuple[int, dict[str, Any]]:
        calls.append(1)
        return 502, {"error": {"code": "parser_crashed", "message": "stopped"}}

    monkeypatch.setattr(server, "run_child", crash)
    with pytest.raises(ParseError) as exc:
        await parse_document(settings_for(service), "text/markdown", MD, "a.md")
    assert exc.value.code == "parser_failed" and len(calls) == 3


async def test_a_one_off_crash_is_retried_and_succeeds(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = server.run_child
    calls: list[int] = []

    def flaky(*a: Any, **k: Any) -> tuple[int, dict[str, Any]]:
        calls.append(1)
        if len(calls) == 1:
            return 502, {"error": {"code": "parser_timeout", "message": "slow"}}
        return real(*a, **k)

    monkeypatch.setattr(server, "run_child", flaky)
    got = await parse_document(settings_for(service), "text/markdown", MD, "a.md")
    assert got.sections and len(calls) == 2


async def test_the_server_checks_its_input(service: str) -> None:
    async with httpx.AsyncClient(base_url=service) as c:
        assert (await c.get("/health")).status_code == 200
        assert (await c.post("/parse", content=b"x")).status_code == 400  # no mime header
        assert (await c.post("/nowhere", content=b"x")).status_code == 404

    # An oversize declaration is refused from the header alone, before any body is read.
    host, port = service.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    conn.putrequest("POST", "/parse")
    conn.putheader("Content-Length", str(server.MAX_BODY_BYTES + 1))
    conn.putheader("X-Atlas-Mime", "text/plain")
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()


# ---------- containment: these run the child process directly ----------

PY = sys.executable


def test_a_hung_parse_is_killed_at_the_deadline() -> None:
    started = time.monotonic()
    status, body = server.run_child(
        "text/plain",
        "a.txt",
        b"x",
        command=[PY, "-c", "import time; time.sleep(60)"],
        wall_seconds=0.5,
    )
    assert (status, body["error"]["code"]) == (502, "parser_timeout")
    assert time.monotonic() - started < 10


def test_a_crashing_parse_reports_a_crash_and_the_next_file_still_works() -> None:
    status, body = server.run_child(
        "text/plain", "a.txt", b"x", command=[PY, "-c", "import os; os._exit(9)"]
    )
    assert (status, body["error"]["code"]) == (502, "parser_crashed")
    status, body = server.run_child("text/markdown", "a.md", MD)
    assert status == 200 and body["sections"]


@posix_only
def test_memory_is_limited() -> None:
    code = (
        "from atlas.parser_service.child import apply_limits; apply_limits(256, 20);"
        " b = bytearray(1024 * 1024 * 1024); print('allocated')"
    )
    status, body = server.run_child("text/plain", "a.txt", b"x", command=[PY, "-c", code])
    assert status == 502 and body["error"]["code"] == "parser_crashed"


@posix_only
def test_cpu_time_is_limited() -> None:
    code = (
        "from atlas.parser_service.child import apply_limits; apply_limits(512, 1);"
        " while True: pass"
    )
    started = time.monotonic()
    status, body = server.run_child(
        "text/plain", "a.txt", b"x", command=[PY, "-c", code], wall_seconds=20
    )
    assert status == 502 and body["error"]["code"] == "parser_crashed"
    assert time.monotonic() - started < 15


@posix_only
def test_the_child_cannot_write_file_contents(tmp_path: Any) -> None:
    """The size limit stops writes. Where files can be created at all is the container's job,
    which runs with a read-only file system (checked by the sandbox script in CI)."""
    target = tmp_path / "out.txt"
    code = (
        "from atlas.parser_service.child import apply_limits; apply_limits(512, 5);"
        f" open({str(target)!r}, 'w').write('x')"
    )
    server.run_child("text/plain", "a.txt", b"x", command=[PY, "-c", code])
    assert not target.exists() or target.read_bytes() == b""


def test_the_child_does_not_inherit_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_STORAGE_SECRET_KEY", "super-secret-value")
    monkeypatch.setenv("ATLAS_DATABASE_URL", "postgresql://user:pw@db/atlas")
    code = (
        "import os, json; print(json.dumps({'sections': [{'text': json.dumps(dict(os.environ))}]}))"
    )
    status, body = server.run_child("text/plain", "a.txt", b"x", command=[PY, "-c", code])
    seen = body["sections"][0]["text"]
    assert status == 200 and "super-secret-value" not in seen and "ATLAS_DATABASE_URL" not in seen


# ---------- through the real pipeline (needs the database) ----------


async def test_the_pipeline_works_in_service_mode(engine, runtime, actor, service) -> None:  # type: ignore[no-untyped-def]
    runtime.settings = settings_for(service)
    kim = actor("kim")
    tenant = await make_workspace(kim, "Acme")
    files = {"file": ("leave.md", MD, "text/markdown")}
    body = (await kim.call("POST", "/documents/upload", tenant, files=files)).json()
    assert await process_job(engine, runtime, tenant, uuid.UUID(body["job_id"])) == "succeeded"
    hits = (await kim.call("POST", "/search", tenant, json={"query": "annual leave days"})).json()
    assert "25 days" in hits["hits"][0]["text"]


async def test_a_parser_outage_retries_instead_of_failing_the_file(  # type: ignore[no-untyped-def]
    engine, runtime, actor
) -> None:
    runtime.settings = settings_for("http://127.0.0.1:9")
    kim = actor("kim")
    tenant = await make_workspace(kim, "Acme")
    files = {"file": ("leave.md", MD, "text/markdown")}
    body = (await kim.call("POST", "/documents/upload", tenant, files=files)).json()
    assert await process_job(engine, runtime, tenant, uuid.UUID(body["job_id"])) == "retry"
    doc = (await kim.call("GET", f"/documents/{body['document_id']}", tenant)).json()
    assert doc["ingest_status"] != "failed"
    assert json.dumps(doc)  # the document is still there and can be retried


# ---------- text recognition through the service ----------

pytest.importorskip("rapidocr")
from PIL import Image  # noqa: E402

from test_ocr import SENTENCE, encode, merge, scan_pdf, text_image  # noqa: E402


def ocr_calls(monkeypatch: pytest.MonkeyPatch, outcome: Any = None) -> list[list[int]]:
    """Record the batches sent for recognition. `outcome` may replace the real answer."""
    real = server.run_child
    calls: list[list[int]] = []

    def spy(*a: Any, **k: Any) -> tuple[int, dict[str, Any]]:
        if k.get("op") == "ocr":
            calls.append(k["pages"])
            if outcome is not None:
                return outcome(len(calls))
        return real(*a, **k)

    monkeypatch.setattr(server, "run_child", spy)
    return calls


async def test_an_image_goes_through_the_service_and_comes_back_labelled(service: str) -> None:
    data = encode(text_image([SENTENCE]), "PNG")
    got = await parse_document(settings_for(service), "image/png", data, "note.png")
    assert "180" in got.sections[0].text and got.sections[0].extraction == "ocr"


async def test_a_mixed_pdf_through_the_service_matches_in_process(service: str) -> None:
    pdf = merge(
        minimal_pdf("Digital page with the code 7001 inside it."),
        scan_pdf([text_image(["Scanned page with the code 7002 inside it."])]),
    )
    got = await parse_document(settings_for(service), "application/pdf", pdf, "m.pdf")
    assert [s.page for s in got.sections] == [1, 2]
    assert [s.extraction for s in got.sections] == [None, "ocr"]
    assert "7002" in got.sections[1].text


async def test_scanned_pages_are_sent_in_batches_with_the_lease_renewed(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    blank = [Image.new("RGB", (60, 80), "white")] * 12
    pdf = merge(minimal_pdf("A readable digital page with words."), scan_pdf(blank))
    calls = ocr_calls(
        monkeypatch,
        lambda n: (200, {"sections": [{"text": f"scan {n}", "page": 2 + n, "extraction": "ocr"}]}),
    )
    renewed: list[int] = []

    async def progress() -> None:
        renewed.append(1)

    got = await parse_document(
        settings_for(service), "application/pdf", pdf, "long.pdf", progress=progress
    )
    assert [len(c) for c in calls] == [5, 5, 2]
    assert len(renewed) == 4  # the first pass and each of the three batches
    assert got.sections[0].extraction is None


async def test_a_batch_that_keeps_crashing_is_named_for_a_pdf_and_fatal_for_an_image(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    crash = lambda n: (502, {"error": {"code": "parser_crashed", "message": "x"}})  # noqa: E731
    pdf = merge(
        minimal_pdf("A readable digital page with words."),
        scan_pdf([Image.new("RGB", (60, 80), "white")]),
    )
    calls = ocr_calls(monkeypatch, crash)
    got = await parse_document(settings_for(service), "application/pdf", pdf, "c.pdf")
    assert len(calls) == 3 and any("could not be read" in n for n in got.notes)
    assert [s.page for s in got.sections] == [1]

    calls.clear()
    with pytest.raises(ParseError) as exc:
        await parse_document(
            settings_for(service), "image/png", encode(text_image([SENTENCE]), "PNG"), "a.png"
        )
    assert exc.value.code == "parser_failed" and len(calls) == 3


async def test_a_timeout_is_tried_once_more_and_no_further(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = lambda n: (502, {"error": {"code": "parser_timeout", "message": "x"}})  # noqa: E731
    calls = ocr_calls(monkeypatch, slow)
    with pytest.raises(ParseError) as exc:
        await parse_document(
            settings_for(service), "image/png", encode(text_image([SENTENCE]), "PNG"), "a.png"
        )
    assert exc.value.code == "parser_failed" and len(calls) == 2


async def test_the_time_budget_names_the_pages_it_did_not_reach(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = merge(
        minimal_pdf("A readable digital page with words."),
        scan_pdf([Image.new("RGB", (60, 80), "white")] * 7),
    )
    calls = ocr_calls(monkeypatch)
    settings = settings_for(service).model_copy(update={"parser_ocr_file_budget_seconds": -1.0})
    got = await parse_document(settings, "application/pdf", pdf, "slow.pdf")
    assert calls == [] and any("took too long" in n for n in got.notes)


async def test_the_ocr_endpoint_checks_its_input(service: str) -> None:
    async with httpx.AsyncClient(base_url=service) as c:
        base = {"X-Atlas-Mime": "image/png"}
        assert (await c.post("/ocr", headers=base, content=b"x")).status_code == 400
        too_many = {**base, "X-Atlas-Pages": ",".join(str(i) for i in range(1, 12))}
        assert (await c.post("/ocr", headers=too_many, content=b"x")).status_code == 400
        assert (
            await c.post("/ocr", headers={**base, "X-Atlas-Pages": "a"}, content=b"x")
        ).status_code == 400


# ---------- a busy reader ----------


async def test_a_busy_reader_answers_quickly_and_the_job_waits_without_failing(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "BUSY_SECONDS", 0.2)
    settings = settings_for(service).model_copy(update={"parser_busy_poll_seconds": 0.05})
    data = encode(text_image([SENTENCE]), "PNG")

    server.Handler.ocr_slots.acquire()
    async with httpx.AsyncClient(base_url=service) as c:
        resp = await c.post(
            "/ocr", headers={"X-Atlas-Mime": "image/png", "X-Atlas-Pages": "1"}, content=data
        )
    assert resp.status_code == 503 and resp.json()["error"]["code"] == "parser_busy"

    renewed: list[int] = []

    async def progress() -> None:
        renewed.append(1)
        if len(renewed) == 4:  # the other file finished
            server.Handler.ocr_slots.release()

    try:
        got = await parse_document(settings, "image/png", data, "n.png", progress=progress)
    finally:
        if len(renewed) < 4:
            server.Handler.ocr_slots.release()
    assert "180" in got.sections[0].text
    # The lease is renewed before every attempt, including the ones that found the reader busy.
    assert len(renewed) >= 4


async def test_waiting_too_long_for_a_reader_is_a_transient_failure(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "BUSY_SECONDS", 0.05)
    settings = settings_for(service).model_copy(
        update={"parser_busy_poll_seconds": 0.05, "parser_busy_wait_seconds": 0.2}
    )
    server.Handler.ocr_slots.acquire()
    try:
        with pytest.raises(ParserUnavailable):
            await parse_document(
                settings, "image/png", encode(text_image([SENTENCE]), "PNG"), "n.png"
            )
    finally:
        server.Handler.ocr_slots.release()


async def test_time_spent_waiting_does_not_use_up_the_file_budget(
    service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "BUSY_SECONDS", 0.05)
    settings = settings_for(service).model_copy(
        update={"parser_busy_poll_seconds": 0.5, "parser_ocr_file_budget_seconds": 3.0}
    )
    pdf = merge(
        minimal_pdf("A readable digital page with words."),
        scan_pdf([Image.new("RGB", (60, 80), "white")] * 6),
    )
    ocr_calls(monkeypatch, lambda n: (200, {"sections": [], "notes": []}))
    server.Handler.ocr_slots.acquire()
    threading.Timer(4.0, server.Handler.ocr_slots.release).start()
    got = await parse_document(settings, "application/pdf", pdf, "q.pdf")
    # Both batches were read, though more than the whole budget went by while waiting.
    assert not any("took too long" in n for n in got.notes)


# ---------- pictures through the service ----------


async def test_pictures_come_back_through_the_service(service: str) -> None:
    from atlas.ingestion.parser_client import extract_pictures
    from test_pictures import chart

    data = encode(chart(), "PNG")
    pictures, notes = await extract_pictures(settings_for(service), "image/png", data, "c.png")
    assert notes == [] and len(pictures) == 1 and pictures[0].png.startswith(b"\x89PNG")


async def test_a_hostile_image_is_refused_by_the_pictures_operation(service: str) -> None:
    from atlas.ingestion.parser_client import extract_pictures

    huge = encode(Image.new("L", (7000, 6000), 255), "PNG")
    with pytest.raises(ParseError) as exc:
        await extract_pictures(settings_for(service), "image/png", huge, "h.png")
    assert exc.value.code == "image_too_large"
