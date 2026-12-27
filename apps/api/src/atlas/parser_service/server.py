"""A small HTTP server in front of the one-file-per-process parser.

POST /parse   headers X-Atlas-Mime and X-Atlas-Filename (percent-encoded), body = file bytes.
              The cheap first pass. 200 {"sections", "ocr_pages", "notes"}, 422 {"error": {code,
              message}} for a file that cannot be read (permanent), 502 {"error": {"code":
              "parser_timeout" | "parser_crashed"}}.
POST /ocr     the same headers plus X-Atlas-Pages (comma separated, 1-based). Recognises those
              pages or frames with the larger limits. 200 {"sections", "notes"}.
POST /pictures the same headers. Finds pictures worth describing and returns them as PNGs
              (base64) with the recognition limits. 200 {"pictures": [{"page", "png"}], "notes"}.
GET  /health  200 when the server is up.

The server keeps no state between files. It never logs file names or content.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import atlas

MAX_BODY_BYTES = 32 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
# Limits per kind of work. Text parsing is cheap and gets tight limits. Recognition needs more
# time, and more address space because ONNX Runtime reserves a lot; its real memory use is small.
# A file only gets the larger ones for the pages that need recognition. Measured on a CI runner:
# five dense A4 pages took 24 s wall time (see infra/ops/check-parser-sandbox.sh), and the CPU
# limit counts every thread, so it is set well above the wall time of a normal batch.
WALL_SECONDS = 25.0
OCR_WALL_SECONDS = 90.0
OCR_MEMORY_MB = 4096
OCR_CPU_SECONDS = 120
MAX_PAGES_PER_REQUEST = 10
BUSY_SECONDS = 5.0
OPS = {"/parse": "text", "/ocr": "ocr", "/pictures": "pictures", "/tables": "tables"}
CHILD_COMMAND = [sys.executable, "-m", "atlas.parser_service.child"]


def run_child(
    mime: str,
    filename: str,
    data: bytes,
    *,
    op: str = "text",
    pages: list[int] | None = None,
    command: list[str] | None = None,
    wall_seconds: float | None = None,
    memory_mb: int | None = None,
    cpu_seconds: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Parse one file in its own process. Returns the HTTP status and the JSON body to send."""
    ocr = op in ("ocr", "pictures")
    wall_seconds = wall_seconds or (OCR_WALL_SECONDS if ocr else WALL_SECONDS)
    memory_mb = memory_mb or (OCR_MEMORY_MB if ocr else None)
    cpu_seconds = cpu_seconds or (OCR_CPU_SECONDS if ocr else None)
    env = {
        "PATH": os.environ.get("PATH", ""),
        # The package may be installed or only on the path (tests), so say where it is.
        "PYTHONPATH": str(Path(atlas.__file__).resolve().parent.parent),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if memory_mb is not None:
        env["ATLAS_PARSER_MEMORY_MB"] = str(memory_mb)
    if cpu_seconds is not None:
        env["ATLAS_PARSER_CPU_SECONDS"] = str(cpu_seconds)
    header = {"op": op, "mime": mime, "filename": filename, "pages": pages or []}
    payload = json.dumps(header).encode() + b"\n" + data
    proc = subprocess.Popen(  # noqa: S603
        command or CHILD_COMMAND,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        close_fds=True,
    )
    try:
        out, err = proc.communicate(payload, timeout=wall_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return 502, {"error": {"code": "parser_timeout", "message": "The parser took too long."}}
    except BrokenPipeError:
        # The child died before reading everything, which is a crash like any other.
        proc.kill()
        proc.communicate()
        return 502, {"error": {"code": "parser_crashed", "message": "The parser stopped."}}
    if proc.returncode != 0 or not out or len(out) > MAX_OUTPUT_BYTES:
        # stderr can quote the file, so only its last line goes to the log, and never to the caller.
        tail = err.decode(errors="replace").strip().splitlines()[-1:] or [""]
        print(f"parser child failed code={proc.returncode} last={tail[0][:200]!r}", file=sys.stderr)
        return 502, {"error": {"code": "parser_crashed", "message": "The parser stopped."}}
    try:
        body = json.loads(out)
    except ValueError:
        return 502, {"error": {"code": "parser_crashed", "message": "The parser stopped."}}
    return (422 if "error" in body else 200), body


class Handler(BaseHTTPRequestHandler):
    server_version = "AtlasParser"
    timeout = 30  # a client that stalls mid-upload is dropped
    slots = threading.BoundedSemaphore(int(os.environ.get("ATLAS_PARSER_CONCURRENCY", "2")))
    # One recognition at a time: it is the heavy work, and it must not crowd out text parsing.
    ocr_slots = threading.BoundedSemaphore(int(os.environ.get("ATLAS_PARSER_OCR_CONCURRENCY", "1")))

    def _send(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": {"code": "not_found", "message": "Not found."}})

    def do_POST(self) -> None:
        if self.path not in OPS:
            self._send(404, {"error": {"code": "not_found", "message": "Not found."}})
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
            self._send(413, {"error": {"code": "file_too_large", "message": "Too large."}})
            return
        mime = self.headers.get("X-Atlas-Mime", "")
        if not mime:
            self._send(400, {"error": {"code": "bad_request", "message": "Missing mime type."}})
            return
        filename = unquote(self.headers.get("X-Atlas-Filename", ""))
        pages: list[int] = []
        if self.path == "/ocr":
            raw = self.headers.get("X-Atlas-Pages", "")
            if not raw or not all(p.strip().isdigit() for p in raw.split(",")):
                self._send(400, {"error": {"code": "bad_request", "message": "Missing pages."}})
                return
            pages = [int(p) for p in raw.split(",")]
            if len(pages) > MAX_PAGES_PER_REQUEST:
                self._send(400, {"error": {"code": "bad_request", "message": "Too many pages."}})
                return
        data = self.rfile.read(int(length))
        slots = self.slots if self.path in ("/parse", "/tables") else self.ocr_slots
        # Waiting for a slot is bounded: a caller that is told "busy" asks again, which is cheaper
        # than a connection that sits until the caller gives up while the work still runs.
        if not slots.acquire(timeout=BUSY_SECONDS):
            self._send(503, {"error": {"code": "parser_busy", "message": "All readers are busy."}})
            return
        try:
            status, body = run_child(mime, filename, data, op=OPS[self.path], pages=pages)
        finally:
            slots.release()
        self._send(status, body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None  # request lines can carry names; the status goes to the caller instead


def main() -> None:
    port = int(os.environ.get("ATLAS_PARSER_PORT", "8090"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104
    print(f"parser listening on {port}", file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
