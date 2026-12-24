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
    assert got == parse(mime, data, name) and got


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
    assert got and len(calls) == 2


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
